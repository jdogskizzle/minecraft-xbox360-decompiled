// Applies virtual-slot names from a TSV (columns: class, slot, name, comment; slot N for the
// primary vtable or offXX:N for a secondary vtable at offset XX) across class
// hierarchies: for class C and slot N, every function named vfunc_N that RecoverRttiClasses
// put in C or in a class derived from C (i.e. C's implementation and every override of that
// slot) is renamed to the given name. Run after RecoverRttiClasses.java.
// Script argument: the TSV path.
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.symbol.*;
import java.nio.file.*;
import java.util.*;

public class ApplyVslotNames extends GhidraScript {
    Memory mem;
    Map<GhidraClass, Set<GhidraClass>> ancestors = new HashMap<>();

    Address ptr(Address a) throws Exception {
        return toAddr(mem.getInt(a) & 0xFFFFFFFFL);
    }

    void loadHierarchy() throws Exception {
        SymbolTable st = currentProgram.getSymbolTable();
        Map<String, GhidraClass> byTd = new HashMap<>();
        Map<GhidraClass, Address> chdOf = new HashMap<>();
        SymbolIterator it = st.getSymbols("vftable");
        while (it.hasNext()) {
            Symbol s = it.next();
            if (!(s.getParentNamespace() instanceof GhidraClass c)) continue;
            Address col = ptr(s.getAddress().subtract(4));
            byTd.put(ptr(col.add(12)).toString(), c);
            chdOf.put(c, ptr(col.add(16)));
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

    // "A::B<C::D>" -> [A, B<C::D>]: only the :: outside template brackets separate namespaces
    private static List<String> scopes(String name) {
        List<String> out = new ArrayList<>();
        int depth = 0, from = 0;
        for (int i = 0; i < name.length(); i++) {
            char c = name.charAt(i);
            if (c == '<') depth++;
            else if (c == '>') depth--;
            else if (depth == 0 && name.startsWith("::", i)) { out.add(name.substring(from, i)); from = i + 2; i++; }
        }
        out.add(name.substring(from));
        return out;
    }

    @Override
    public void run() throws Exception {
        mem = currentProgram.getMemory();
        loadHierarchy();
        SymbolTable st = currentProgram.getSymbolTable();
        int renamed = 0, rules = 0, errors = 0;
        // index the still-unnamed slot functions once (vfunc_N / vfunc_offXX_N) instead of
        // scanning every function for every rule
        Map<String, List<Function>> byName = new HashMap<>();
        for (Function f : currentProgram.getFunctionManager().getFunctions(true))
            if (f.getName().startsWith("vfunc_")) byName.computeIfAbsent(f.getName(), k -> new ArrayList<>()).add(f);
        for (String line : Files.readAllLines(Path.of(getScriptArgs()[0]))) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("class\t")) continue;
            String[] c = line.split("\t", -1);
            rules++;
            Namespace ns = currentProgram.getGlobalNamespace();
            for (String part : scopes(c[0])) ns = ns == null ? null : st.getNamespace(part, ns);
            if (!(ns instanceof GhidraClass base)) {
                printerr("vslots: no class " + c[0]);
                errors++;
                continue;
            }
            // slot is "N" for the primary vtable, or "offXX:N" for a secondary (interface) vtable
            // at offset XX, matching RecoverRttiClasses' vfunc_N / vfunc_offXX_N names
            String slotSpec = c[1].trim();
            String from = slotSpec.contains(":")
                    ? "vfunc_" + slotSpec.substring(0, slotSpec.indexOf(':')) + "_" + Integer.parseInt(slotSpec.substring(slotSpec.indexOf(':') + 1))
                    : "vfunc_" + Integer.parseInt(slotSpec);
            String to = c[2].trim();
            for (Function f : new ArrayList<>(byName.getOrDefault(from, List.of()))) {
                if (!f.getName().equals(from)) continue;
                if (!(f.getParentNamespace() instanceof GhidraClass owner)) continue;
                if (owner != base && !ancestors.getOrDefault(owner, Set.of()).contains(base)) continue;
                f.setName(to, SourceType.ANALYSIS);
                renamed++;
            }
        }
        println(String.format("vslots: %d rules, %d functions renamed, %d errors", rules, renamed, errors));
        if (errors > 0) throw new IllegalStateException(errors + " vslot rules failed");
    }
}
