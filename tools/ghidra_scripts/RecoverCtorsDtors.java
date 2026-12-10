// Names constructors and destructors from where vtable addresses are written.
// Run after RecoverRttiClasses.java. MSVC constructors and destructors both store the
// class's vtable pointer; on PowerPC the address is built with lis + addi/ori, which this
// script finds by scanning instructions (Ghidra's own references miss some of them).
//   - the function in vtable slot 0 is the (scalar deleting) virtual destructor, confirmed
//     per class when it stores the vtable of the class or a base, or calls a function that does
//   - a non-virtual function storing base B's vtable, called from the destructor of B or of a
//     class derived from B, is ~B (followed transitively down the hierarchy)
//   - any other non-virtual function storing C's vtable is a constructor of C
// A function storing several vtables (inlined base constructors) belongs to the most
// derived class among them; when they are unrelated (a helper object built inline), to the
// class with the deepest hierarchy. Only placeholder names, or vfunc_0 for the virtual
// destructor, are replaced. Script argument "dry" prints statistics without renaming.
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.lang.Register;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.scalar.Scalar;
import ghidra.program.model.symbol.*;
import java.util.*;
import java.util.regex.Pattern;

public class RecoverCtorsDtors extends GhidraScript {
    static final Pattern PLACEHOLDER = Pattern.compile("(Function|FUN)_[0-9A-Fa-f]{8}");

    static class Vt {
        GhidraClass cls;
        Address addr;
        boolean primary;
        List<Address> entries = new ArrayList<>();
    }

    Memory mem;
    SymbolTable st;
    Map<Long, Vt> vtByAddr = new HashMap<>();
    Map<GhidraClass, Vt> primary = new HashMap<>();
    Map<GhidraClass, Set<GhidraClass>> ancestors = new HashMap<>();
    Map<Address, Set<GhidraClass>> virtualIn = new HashMap<>();  // function -> classes whose vtables hold it

    boolean isCode(Address a) {
        MemoryBlock b = mem.getBlock(a);
        return b != null && b.isExecute() && (a.getOffset() & 3) == 0;
    }

    Address ptr(Address a) throws Exception {
        return toAddr(mem.getInt(a) & 0xFFFFFFFFL);
    }

    // Class namespace from an RTTI type descriptor name, via the vftable labels' owners.
    void loadVtables() throws Exception {
        SymbolIterator it = st.getAllSymbols(true);
        while (it.hasNext()) {
            Symbol s = it.next();
            if (!(s.getParentNamespace() instanceof GhidraClass)) continue;
            String n = s.getName();
            if (!n.equals("vftable") && !n.startsWith("vftable_for_") && !n.startsWith("vftable_off_")) continue;
            Vt t = new Vt();
            t.cls = (GhidraClass) s.getParentNamespace();
            t.addr = s.getAddress();
            t.primary = n.equals("vftable");
            vtByAddr.put(t.addr.getOffset(), t);
            if (t.primary) primary.put(t.cls, t);
        }
        Set<Long> starts = vtByAddr.keySet();
        for (Vt t : vtByAddr.values()) {
            for (int i = 0; ; i++) {
                Address e = t.addr.add(4L * i);
                if (i > 0 && starts.contains(e.getOffset())) break;
                Address p = ptr(e);
                if (!isCode(p)) break;
                t.entries.add(p);
                virtualIn.computeIfAbsent(p, k -> new HashSet<>()).add(t.cls);
            }
        }
    }

    // Ancestors from RTTI: the complete object locator sits just before each vtable.
    void loadHierarchy() throws Exception {
        Map<String, GhidraClass> byTd = new HashMap<>();
        Map<GhidraClass, Address> chdOf = new HashMap<>();
        for (Vt t : primary.values()) {
            Address col = ptr(t.addr.subtract(4));
            byTd.put(ptr(col.add(12)).toString(), t.cls);
            chdOf.put(t.cls, ptr(col.add(16)));
        }
        for (Map.Entry<GhidraClass, Address> e : chdOf.entrySet()) {
            Address chd = e.getValue();
            int n = mem.getInt(chd.add(8));
            Address arr = ptr(chd.add(12));
            Set<GhidraClass> anc = new HashSet<>();
            for (int j = 1; j < n; j++) {
                GhidraClass b = byTd.get(ptr(ptr(arr.add(4L * j))).toString());
                if (b != null) anc.add(b);
            }
            ancestors.put(e.getKey(), anc);
        }
    }

    // Vtables whose address a function materializes (lis rX,hi ; addi/ori rY,rX,lo).
    Set<Vt> vtablesBuiltBy(Function f) {
        Set<Vt> out = new LinkedHashSet<>();
        Map<Register, Long> hi = new HashMap<>();
        InstructionIterator ii = currentProgram.getListing().getInstructions(f.getBody(), true);
        while (ii.hasNext()) {
            Instruction in = ii.next();
            String m = in.getMnemonicString();
            if (m.equals("lis") && in.getNumOperands() == 2) {
                Register r = in.getRegister(0);
                Scalar s = in.getScalar(1);
                if (r != null && s != null) hi.put(r, (s.getUnsignedValue() & 0xFFFF) << 16);
                continue;
            }
            // Ghidra shows addi with a negative immediate as subi.
            if ((m.equals("addi") || m.equals("subi") || m.equals("ori")) && in.getNumOperands() == 3) {
                Register src = in.getRegister(1);
                Scalar s = in.getScalar(2);
                if (src != null && s != null && hi.containsKey(src)) {
                    long v = switch (m) {
                        case "addi" -> hi.get(src) + s.getSignedValue();
                        case "subi" -> hi.get(src) - Math.abs(s.getSignedValue());
                        default -> hi.get(src) | (s.getUnsignedValue() & 0xFFFF);
                    };
                    Vt t = vtByAddr.get(v & 0xFFFFFFFFL);
                    if (t != null) out.add(t);
                }
            }
            // Any other write to a tracked register invalidates it.
            for (Object o : in.getResultObjects())
                if (o instanceof Register r && !m.equals("lis")) hi.remove(r);
        }
        return out;
    }

    GhidraClass mostDerived(Set<GhidraClass> cs) {
        for (GhidraClass c : cs) {
            boolean ok = true;
            for (GhidraClass d : cs)
                if (d != c && !ancestors.getOrDefault(c, Set.of()).contains(d)) { ok = false; break; }
            if (ok) return c;
        }
        // Unrelated classes: a constructor that also builds a helper object inline (e.g. Vex
        // writing Vex::VexMoveControl's vtable). Take the class with the deepest hierarchy, if
        // unique; the object being constructed is far deeper than its helpers.
        GhidraClass best = null;
        int bestDepth = -1;
        boolean tie = false;
        for (GhidraClass c : cs) {
            int depth = ancestors.getOrDefault(c, Set.of()).size();
            if (depth > bestDepth) { best = c; bestDepth = depth; tie = false; }
            else if (depth == bestDepth) tie = true;
        }
        if (tie || best == null) return null;
        for (GhidraClass d : cs)  // anything related to best must be one of its bases
            if (d != best && ancestors.getOrDefault(d, Set.of()).contains(best)) return null;
        return best;
    }

    boolean isException(GhidraClass c) {
        if (isExceptionRoot(c)) return true;
        for (GhidraClass a : ancestors.getOrDefault(c, Set.of())) if (isExceptionRoot(a)) return true;
        return false;
    }

    static boolean isExceptionRoot(GhidraClass c) {
        String n = c.getName(true);
        return n.equals("std::exception") || n.equals("stdext::exception");
    }

    boolean selfOrBase(GhidraClass c, GhidraClass x) {
        return x != null && (x == c || ancestors.getOrDefault(c, Set.of()).contains(x));
    }

    boolean rename(Function f, GhidraClass cls, String name, boolean dry) throws Exception {
        String cur = f.getName();
        if (!PLACEHOLDER.matcher(cur).matches() && !cur.equals("vfunc_0")) return false;
        if (dry) return true;
        f.setParentNamespace(cls);
        f.setName(name, SourceType.ANALYSIS);
        return true;
    }

    @Override
    public void run() throws Exception {
        boolean dry = Arrays.asList(getScriptArgs()).contains("dry");
        mem = currentProgram.getMemory();
        st = currentProgram.getSymbolTable();
        loadVtables();
        loadHierarchy();
        println(String.format("ctor/dtor: %d vtables, %d classes with a primary vtable", vtByAddr.size(), primary.size()));

        // 1. Which functions build which classes' vtables.
        Map<Function, GhidraClass> builder = new HashMap<>();
        Map<GhidraClass, List<Function>> builtBy = new HashMap<>();
        int scanned = 0;
        for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
            monitor.checkCancelled();
            scanned++;
            Set<Vt> vts = vtablesBuiltBy(f);
            if (vts.isEmpty()) continue;
            Set<GhidraClass> cs = new HashSet<>();
            for (Vt t : vts) cs.add(t.cls);
            // Exception objects (std/stdext::exception and subclasses) are often built inline,
            // e.g. a bad_alloc throw path inlined into container code; they are never the owner
            // when another class's vtable is written, and own an exception-only writer only if it
            // is small enough to be their constructor.
            Set<GhidraClass> nonExc = new HashSet<>();
            for (GhidraClass k : cs) if (!isException(k)) nonExc.add(k);
            GhidraClass c;
            if (!nonExc.isEmpty()) c = mostDerived(nonExc);
            else c = f.getBody().getNumAddresses() <= 96 ? mostDerived(cs) : null;
            if (c == null) continue;
            builder.put(f, c);
            builtBy.computeIfAbsent(c, k -> new ArrayList<>()).add(f);
        }

        // 2. Virtual destructors: slot 0, confirmed per class when the function writes, or
        //    calls something that writes, the vtable of the class or one of its bases (derived
        //    destructors may skip storing their own vtable).
        Map<GhidraClass, Function> virtDtor = new HashMap<>();
        for (Map.Entry<GhidraClass, Vt> e : primary.entrySet()) {
            GhidraClass c = e.getKey();
            Vt t = e.getValue();
            if (t.entries.isEmpty()) continue;
            Function f = getFunctionAt(t.entries.get(0));
            if (f == null) continue;
            boolean confirmed = selfOrBase(c, builder.get(f));
            if (!confirmed)
                for (Function callee : f.getCalledFunctions(monitor))
                    if (!virtualIn.containsKey(callee.getEntryPoint()) && selfOrBase(c, builder.get(callee))) { confirmed = true; break; }
            if (confirmed) virtDtor.put(c, f);
        }

        // 3. Destructors: a non-virtual vtable writer for class B, called from the destructor
        //    of B or of a class derived from B, is ~B. Followed transitively (~C calls ~B ...).
        Set<Function> dtors = new HashSet<>();
        Deque<Map.Entry<Function, GhidraClass>> work = new ArrayDeque<>();
        for (Map.Entry<GhidraClass, Function> e : virtDtor.entrySet()) work.push(Map.entry(e.getValue(), e.getKey()));
        Set<Function> seen = new HashSet<>();
        while (!work.isEmpty()) {
            Map.Entry<Function, GhidraClass> cur = work.pop();
            for (Function callee : cur.getKey().getCalledFunctions(monitor)) {
                GhidraClass b = builder.get(callee);
                if (b == null || virtualIn.containsKey(callee.getEntryPoint()) || !selfOrBase(cur.getValue(), b)) continue;
                dtors.add(callee);
                if (seen.add(callee)) work.push(Map.entry(callee, b));
            }
        }

        // 4. Name them.
        int nVirt = 0, nDtor = 0, nCtor = 0, skipped = 0, classesWithCtor = 0;
        // A virtual destructor shared by several classes lives in the most-base class holding it
        // (RecoverRttiClasses put it there); name it after that class.
        for (Function f : new HashSet<>(virtDtor.values())) {
            GhidraClass owner = f.getParentNamespace() instanceof GhidraClass g ? g : null;
            if (owner == null)
                for (Map.Entry<GhidraClass, Function> e : virtDtor.entrySet()) if (e.getValue() == f) { owner = e.getKey(); break; }
            if (rename(f, owner, "~" + owner.getName() + "_deleting", dry)) nVirt++; else skipped++;
        }
        // Which class each destructor belongs to. Usually the class whose vtable it writes, but
        // when a class has several candidates, the extra ones called only from one derived
        // class's virtual destructor are that class's destructor with the base's inlined and its
        // own vtable store elided (e.g. ~ZombieVillager containing ~Zombie).
        Map<Function, GhidraClass> vdtorClass = new HashMap<>();
        for (Map.Entry<GhidraClass, Function> e : virtDtor.entrySet()) vdtorClass.put(e.getValue(), e.getKey());
        Map<Function, GhidraClass> dtorOwner = new HashMap<>();
        for (Map.Entry<GhidraClass, List<Function>> e : builtBy.entrySet()) {
            List<Function> cands = new ArrayList<>();
            for (Function f : e.getValue()) if (dtors.contains(f)) cands.add(f);
            Function main = null;
            for (Function f : cands)
                if (main == null || f.getCallingFunctions(monitor).size() > main.getCallingFunctions(monitor).size()) main = f;
            for (Function f : cands) {
                GhidraClass owner = e.getKey();
                if (f != main) {
                    Set<GhidraClass> callerClasses = new HashSet<>();
                    boolean allVdtor = true;
                    for (Function c : f.getCallingFunctions(monitor)) {
                        GhidraClass vc = vdtorClass.get(c);
                        if (vc == null) { allVdtor = false; break; }
                        callerClasses.add(vc);
                    }
                    if (allVdtor && callerClasses.size() == 1) {
                        GhidraClass d = callerClasses.iterator().next();
                        if (d != owner && selfOrBase(d, owner)) owner = d;
                    }
                }
                dtorOwner.put(f, owner);
            }
        }

        for (Map.Entry<GhidraClass, List<Function>> e : builtBy.entrySet()) {
            boolean any = false;
            for (Function f : e.getValue()) {
                if (virtualIn.containsKey(f.getEntryPoint())) continue;
                if (dtors.contains(f)) {
                    GhidraClass owner = dtorOwner.get(f);
                    if (rename(f, owner, "~" + owner.getName(), dry)) nDtor++; else skipped++;
                } else {
                    if (rename(f, e.getKey(), e.getKey().getName(), dry)) { nCtor++; any = true; } else skipped++;
                }
            }
            if (any) classesWithCtor++;
        }
        println(String.format("ctor/dtor: scanned %d functions, %d build a vtable, for %d classes",
                scanned, builder.size(), builtBy.size()));
        println(String.format("ctor/dtor: virtual dtors=%d dtors=%d ctors=%d (classes with a ctor=%d) kept-existing-name=%d%s",
                nVirt, nDtor, nCtor, classesWithCtor, skipped, dry ? " [dry run]" : ""));
        if (dry) {
            for (String cn : new String[] { "Zombie", "Drowned", "Husk", "Monster", "LivingEntity", "KickPlayerPacket" }) {
                Namespace ns = st.getNamespace(cn, currentProgram.getGlobalNamespace());
                if (!(ns instanceof GhidraClass c)) continue;
                StringBuilder sb = new StringBuilder(cn + ":");
                if (virtDtor.containsKey(c)) sb.append(" vdtor@").append(virtDtor.get(c).getEntryPoint());
                for (Function f : builtBy.getOrDefault(c, List.of()))
                    sb.append(dtors.contains(f) ? " dtor(" + dtorOwner.get(f).getName() + ")@" : virtualIn.containsKey(f.getEntryPoint()) ? " virt@" : " ctor@").append(f.getEntryPoint());
                println("ctor/dtor: " + sb);
            }
        }
    }
}
