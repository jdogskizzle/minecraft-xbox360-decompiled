// Builds C++ classes from MSVC RTTI (after XEXLoaderWV's "XEX RTTI Analyzer" has labelled it):
//  - one Ghidra class per RTTI type that has a vtable, nested in its real namespaces
//  - vtables labelled `vftable` (primary) or `vftable_for_<Base>` (secondary, multiple inheritance)
//  - each virtual function moved into the most-base class whose vtable holds it and named
//    vfunc_<slot>; functions the linker folded across unrelated classes are left alone
// Only placeholder names (Function_XXXXXXXX / FUN_XXXXXXXX) are ever replaced.
// Optional script argument: path of a TSV summary to write (class, bases, vtable, slots).
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.app.util.demangler.DemangledObject;
import ghidra.app.util.demangler.DemanglerUtil;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.*;
import ghidra.program.model.listing.GhidraClass;
import ghidra.app.util.NamespaceUtils;
import java.io.PrintWriter;
import java.util.*;
import java.util.regex.Pattern;

public class RecoverRttiClasses extends GhidraScript {
    static final Pattern PLACEHOLDER = Pattern.compile("(Function|FUN)_[0-9A-Fa-f]{8}");

    static class Vt {
        Address addr;
        int offset;
        String label;
        List<Address> entries = new ArrayList<>();
    }

    static class Cls {
        String mangled;
        String name;                       // demangled, e.g. "std::vector<int>"
        List<String> directBases = new ArrayList<>();
        Set<String> ancestors = new HashSet<>();
        Map<Integer, String> baseAtOffset = new HashMap<>();
        List<Vt> vtables = new ArrayList<>();
        GhidraClass ns;
    }

    static class Use {
        Cls cls;
        Vt vt;
        int slot;
        Use(Cls c, Vt v, int s) { cls = c; vt = v; slot = s; }
    }

    Memory mem;
    SymbolTable st;
    Map<String, Cls> classes = new TreeMap<>();

    Address ptr(Address a) throws Exception {
        return toAddr(mem.getInt(a) & 0xFFFFFFFFL);
    }

    String cstr(Address a) throws Exception {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 1024; i++) {
            byte b = mem.getByte(a.add(i));
            if (b == 0) break;
            sb.append((char) (b & 0xFF));
        }
        return sb.toString();
    }

    boolean isCode(Address a) {
        MemoryBlock b = mem.getBlock(a);
        return b != null && b.isExecute() && (a.getOffset() & 3) == 0;
    }

    // ".?AVFoo@Bar@@" -> "Bar::Foo", using Ghidra's demangler on the matching ??_R0 symbol.
    String demangle(String mangled) {
        try {
            DemangledObject d = DemanglerUtil.demangle("??_R0" + mangled.substring(1) + "@8");
            if (d != null) {
                // Ghidra returns e.g. "class_Foo<struct_Bar,int>_`RTTI_Type_Descriptor'"
                // (spaces already turned into '_') -> "Foo<Bar,int>"
                String ns = d.getNamespaceString();
                if (ns != null && !ns.isEmpty()) {
                    ns = ns.replaceAll("[_ ]*`RTTI[_ ]Type[_ ]Descriptor'$", "")
                            .replaceAll("(^|(?<=[<,]))[_ ]*(class|struct|union|enum)[_ ]", "")
                            .replaceAll("_+(?=[>,*&])", "")
                            .trim();
                    if (!ns.isEmpty() && !ns.contains("`")) return ns;
                }
            }
        } catch (Throwable t) {
            // fall through to the simple parser
        }
        String body = mangled.replaceFirst("^\\.\\?A[VU]", "").replaceFirst("@@$", "");
        if (body.contains("?")) {
            // e.g. classes local to a function: keep just the class name
            return "local_classes::" + body.substring(0, body.indexOf('@') < 0 ? body.length() : body.indexOf('@'));
        }
        List<String> parts = new ArrayList<>(Arrays.asList(body.split("@")));
        Collections.reverse(parts);
        return String.join("::", parts);
    }

    // Split "a::b<c::d>::e" on top-level "::" only.
    static List<String> splitPath(String name) {
        List<String> out = new ArrayList<>();
        int depth = 0, start = 0;
        for (int i = 0; i < name.length(); i++) {
            char c = name.charAt(i);
            if (c == '<') depth++;
            else if (c == '>') depth--;
            else if (depth == 0 && c == ':' && i + 1 < name.length() && name.charAt(i + 1) == ':') {
                out.add(name.substring(start, i));
                start = i + 2;
                i++;
            }
        }
        out.add(name.substring(start));
        out.removeIf(String::isEmpty);
        if (out.isEmpty()) out.add("unnamed");
        return out;
    }

    static String clean(String s) {
        return SymbolUtilities.replaceInvalidChars(s, true);
    }

    Cls readClass(Address td, Address chd) throws Exception {
        String mangled = cstr(td.add(8));
        Cls c = classes.get(mangled);
        if (c != null) return c;
        c = new Cls();
        c.mangled = mangled;
        c.name = demangle(mangled);
        int n = mem.getInt(chd.add(8));
        Address arr = ptr(chd.add(12));
        String[] names = new String[n];
        int[] contained = new int[n];
        for (int j = 0; j < n; j++) {
            Address bcd = ptr(arr.add(4L * j));
            names[j] = cstr(ptr(bcd).add(8));
            contained[j] = mem.getInt(bcd.add(4));
            int mdisp = mem.getInt(bcd.add(8));
            if (j > 0) {
                c.ancestors.add(names[j]);
                c.baseAtOffset.putIfAbsent(mdisp, names[j]);
            }
        }
        for (int j = 1; j < n; j += contained[j] + 1) c.directBases.add(names[j]);
        classes.put(mangled, c);
        return c;
    }

    GhidraClass classNamespace(String fullName) throws Exception {
        List<String> path = splitPath(fullName);
        Namespace parent = currentProgram.getGlobalNamespace();
        for (int i = 0; i < path.size(); i++) {
            String part = clean(path.get(i));
            boolean last = i == path.size() - 1;
            Namespace ns = st.getNamespace(part, parent);
            if (ns == null) {
                ns = last ? st.createClass(parent, part, SourceType.ANALYSIS)
                        : st.createNameSpace(parent, part, SourceType.ANALYSIS);
            } else if (last && !(ns instanceof GhidraClass)) {
                ns = NamespaceUtils.convertNamespaceToClass(ns);
            }
            parent = ns;
        }
        return (GhidraClass) parent;
    }

    @Override
    public void run() throws Exception {
        mem = currentProgram.getMemory();
        st = currentProgram.getSymbolTable();

        // 1. Collect vtables via the labels the XEX RTTI analyzer created.
        List<Symbol> vtSyms = new ArrayList<>();
        SymbolIterator it = st.getSymbolIterator("vftable_*", true);
        while (it.hasNext()) vtSyms.add(it.next());
        Set<Address> vtStarts = new HashSet<>();
        for (Symbol s : vtSyms) vtStarts.add(s.getAddress());

        int bad = 0;
        for (Symbol s : vtSyms) {
            monitor.checkCancelled();
            Address v = s.getAddress();
            Address col = ptr(v.subtract(4));
            if (mem.getInt(col) != 0) { bad++; continue; }
            Address td = ptr(col.add(12));
            if (!cstr(td.add(8)).startsWith(".?A")) { bad++; continue; }
            Cls c = readClass(td, ptr(col.add(16)));
            Vt t = new Vt();
            t.addr = v;
            t.offset = mem.getInt(col.add(4));
            for (int i = 0; ; i++) {
                Address e = v.add(4L * i);
                if (i > 0 && vtStarts.contains(e)) break;
                Address p = ptr(e);
                if (!isCode(p)) break;
                t.entries.add(p);
            }
            c.vtables.add(t);
        }

        // 2. Classes and vtable labels.
        for (Cls c : classes.values()) {
            monitor.checkCancelled();
            c.ns = classNamespace(c.name);
            for (Vt t : c.vtables) {
                if (t.offset == 0) {
                    t.label = "vftable";
                } else {
                    String base = c.baseAtOffset.get(t.offset);
                    t.label = base != null && classes.containsKey(base)
                            ? "vftable_for_" + clean(splitPath(classes.get(base).name).get(splitPath(classes.get(base).name).size() - 1))
                            : String.format("vftable_off_%X", t.offset);
                }
                Symbol sym = st.getSymbol(t.label, t.addr, c.ns);
                if (sym == null) sym = st.createLabel(t.addr, t.label, c.ns, SourceType.ANALYSIS);
                sym.setPrimary();
            }
        }

        // 3. Ownership of virtual functions.
        Map<Address, List<Use>> uses = new HashMap<>();
        for (Cls c : classes.values())
            for (Vt t : c.vtables)
                for (int i = 0; i < t.entries.size(); i++)
                    uses.computeIfAbsent(t.entries.get(i), k -> new ArrayList<>()).add(new Use(c, t, i));

        int created = 0, renamed = 0, kept = 0, folded = 0;
        for (Map.Entry<Address, List<Use>> e : uses.entrySet()) {
            monitor.checkCancelled();
            Address fa = e.getKey();
            Function f = getFunctionAt(fa);
            if (f == null) {
                if (getInstructionAt(fa) == null) disassemble(fa);
                f = createFunction(fa, null);
                if (f == null) continue;
                created++;
            }
            Set<Cls> users = new HashSet<>();
            for (Use u : e.getValue()) users.add(u.cls);
            Cls owner = null;
            for (Cls cand : users) {
                boolean ok = true;
                for (Cls d : users) if (d != cand && !d.ancestors.contains(cand.mangled)) { ok = false; break; }
                if (ok) { owner = cand; break; }
            }
            if (owner == null) { folded++; continue; }
            if (!PLACEHOLDER.matcher(f.getName()).matches()) { kept++; continue; }
            Use best = null;
            for (Use u : e.getValue())
                if (u.cls == owner && (best == null || u.vt.offset < best.vt.offset || (u.vt.offset == best.vt.offset && u.slot < best.slot)))
                    best = u;
            String name = best.vt.offset == 0 ? "vfunc_" + best.slot
                    : String.format("vfunc_off%X_%d", best.vt.offset, best.slot);
            try {
                f.setParentNamespace(owner.ns);
                f.setName(name, SourceType.ANALYSIS);
            } catch (ghidra.util.exception.DuplicateNameException ex) {
                f.setName(name + "_" + fa, SourceType.ANALYSIS);
            }
            renamed++;
        }

        int roots = 0, maxDepth = 0;
        for (Cls c : classes.values()) {
            if (c.directBases.isEmpty()) roots++;
            maxDepth = Math.max(maxDepth, c.ancestors.size());
        }
        int vts = 0;
        for (Cls c : classes.values()) vts += c.vtables.size();
        println(String.format("rtti: classes=%d vtables=%d unreadable=%d root-classes=%d max-ancestors=%d",
                classes.size(), vts, bad, roots, maxDepth));
        println(String.format("rtti: virtual functions=%d named=%d created=%d already-named=%d folded/shared=%d",
                uses.size(), renamed, created, kept, folded));

        String[] args = getScriptArgs();
        if (args.length > 0) {
            try (PrintWriter w = new PrintWriter(args[0])) {
                w.println("class\tdirect_bases\tvtable\toffset\tslots");
                for (Cls c : classes.values()) {
                    List<String> bases = new ArrayList<>();
                    for (String b : c.directBases) bases.add(classes.containsKey(b) ? classes.get(b).name : demangle(b));
                    for (Vt t : c.vtables)
                        w.printf("%s\t%s\t%s\t%X\t%d%n", c.name, String.join(", ", bases), t.addr, t.offset, t.entries.size());
                }
            }
            println("rtti: wrote " + args[0]);
        }
    }
}
