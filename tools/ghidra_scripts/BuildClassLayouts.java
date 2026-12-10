// Recovers field layouts for class structures from how methods use `this`.
// For each class with a structure (BuildClassTypes.java), every method in its namespace with a
// typed `this` is decompiled and Ghidra's FillOutStructureHelper reports the offsets and sizes
// accessed through `this`. Votes are collected per class; a class's layout also includes the
// observations of its primary bases (mdisp 0: their layout is the prefix of the derived one).
// The winning size per offset becomes an undefinedN field named field_0xNN (vtbl at 0 kept),
// skipping offsets that would overlap an already placed field.
// Script arguments: optional comma-separated class names to limit the run (for testing).
//@category MCX
import ghidra.app.decompiler.*;
import ghidra.app.decompiler.util.FillOutStructureHelper;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.data.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.pcode.*;
import ghidra.program.model.symbol.*;
import java.util.*;

public class BuildClassLayouts extends GhidraScript {
    Memory mem;

    Address ptr(Address a) throws Exception {
        return toAddr(mem.getInt(a) & 0xFFFFFFFFL);
    }

    @Override
    public void run() throws Exception {
        mem = currentProgram.getMemory();
        SymbolTable st = currentProgram.getSymbolTable();
        DataTypeManager dtm = currentProgram.getDataTypeManager();
        Set<String> only = new HashSet<>();
        if (getScriptArgs().length > 0) only.addAll(Arrays.asList(getScriptArgs()[0].split(",")));

        // classes with a primary vtable, and their primary (offset 0) bases from RTTI
        Map<String, GhidraClass> byTd = new HashMap<>();
        Map<GhidraClass, Address> chdOf = new LinkedHashMap<>();
        SymbolIterator it = st.getSymbols("vftable");
        while (it.hasNext()) {
            Symbol s = it.next();
            if (!(s.getParentNamespace() instanceof GhidraClass c)) continue;
            Address col = ptr(s.getAddress().subtract(4));
            byTd.put(ptr(col.add(12)).toString(), c);
            chdOf.put(c, ptr(col.add(16)));
        }
        Map<GhidraClass, List<GhidraClass>> primaryBases = new HashMap<>();
        for (Map.Entry<GhidraClass, Address> e : chdOf.entrySet()) {
            Address chd = e.getValue();
            int n = mem.getInt(chd.add(8));
            Address arr = ptr(chd.add(12));
            List<GhidraClass> bases = new ArrayList<>();
            for (int j = 1; j < n; j++) {
                Address bcd = ptr(arr.add(4L * j));
                if (mem.getInt(bcd.add(8)) != 0) continue;           // mdisp != 0: not a prefix
                GhidraClass b = byTd.get(ptr(bcd).toString());
                if (b != null) bases.add(b);
            }
            primaryBases.put(e.getKey(), bases);
        }

        // votes: class -> offset -> size -> count
        Map<GhidraClass, Map<Integer, Map<Integer, Integer>>> votes = new HashMap<>();
        DecompInterface d = new DecompInterface();
        DecompileOptions o = new DecompileOptions();
        o.grabFromProgram(currentProgram);
        d.setOptions(o);
        d.toggleSyntaxTree(true);
        d.setSimplificationStyle("decompile");
        d.openProgram(currentProgram);
        FillOutStructureHelper helper = new FillOutStructureHelper(currentProgram, monitor);
        int methods = 0, used = 0;
        long start = System.nanoTime();
        try {
            for (GhidraClass c : chdOf.keySet()) {
                if (!only.isEmpty() && !only.contains(c.getName(true))) continue;
                for (Symbol s : st.getSymbols(c)) {
                    monitor.checkCancelled();
                    if (s.getSymbolType() != SymbolType.FUNCTION) continue;
                    Function f = (Function) s.getObject();
                    if (!"__thiscall".equals(f.getCallingConventionName())) continue;
                    methods++;
                    DecompileResults r = d.decompileFunction(f, 30, monitor);
                    if (!r.decompileCompleted()) continue;
                    HighFunction hf = r.getHighFunction();
                    LocalSymbolMap lsm = hf.getLocalSymbolMap();
                    if (lsm.getNumParams() == 0) continue;
                    HighVariable thisVar = lsm.getParamSymbol(0).getHighVariable();
                    if (thisVar == null) continue;
                    Structure found;
                    try {
                        found = helper.processStructure(thisVar, f, true, false, d);
                    } catch (Exception ex) {
                        continue;
                    }
                    if (found == null) continue;
                    used++;
                    Map<Integer, Map<Integer, Integer>> cv = votes.computeIfAbsent(c, k -> new TreeMap<>());
                    for (DataTypeComponent dc : found.getDefinedComponents())
                        cv.computeIfAbsent(dc.getOffset(), k -> new HashMap<>()).merge(dc.getLength(), 1, Integer::sum);
                }
            }
        } finally {
            d.dispose();
        }

        int classes = 0, fields = 0;
        for (GhidraClass c : chdOf.keySet()) {
            if (!only.isEmpty() && !only.contains(c.getName(true))) continue;
            Map<Integer, Map<Integer, Integer>> merged = new TreeMap<>();
            List<GhidraClass> chain = new ArrayList<>(primaryBases.getOrDefault(c, List.of()));
            chain.add(c);
            for (GhidraClass k : chain)
                for (Map.Entry<Integer, Map<Integer, Integer>> e : votes.getOrDefault(k, Map.of()).entrySet())
                    for (Map.Entry<Integer, Integer> sz : e.getValue().entrySet())
                        merged.computeIfAbsent(e.getKey(), x -> new HashMap<>()).merge(sz.getKey(), sz.getValue(), Integer::sum);
            if (merged.isEmpty()) continue;
            Structure cs = VariableUtilities.findOrCreateClassStruct(c, dtm);
            int placedEnd = cs.getLength() >= 4 ? 4 : 0;          // keep vtbl at 0
            int added = 0;
            for (Map.Entry<Integer, Map<Integer, Integer>> e : merged.entrySet()) {
                int off = e.getKey();
                if (off < placedEnd) continue;
                int size = Collections.max(e.getValue().entrySet(), Map.Entry.comparingByValue()).getKey();
                if (size <= 0 || size > 64) continue;
                if (cs.getLength() < off + size) cs.growStructure(off + size - cs.getLength());
                // never overwrite a component that is already defined (e.g. from an earlier run)
                DataTypeComponent next = cs.getDefinedComponentAtOrAfterOffset(off);
                if (next != null && next.getOffset() < off + size) continue;
                DataTypeComponent cover = cs.getComponentContaining(off);
                if (cover != null && cover.getDataType() != DataType.DEFAULT && cover.getOffset() != off) continue;
                try {
                    cs.replaceAtOffset(off, Undefined.getUndefinedDataType(size), size, String.format("field_0x%x", off), null);
                } catch (IllegalArgumentException ex) {
                    continue;
                }
                placedEnd = off + size;
                added++;
            }
            if (added > 0) { classes++; fields += added; }
        }
        println(String.format("layouts: %d methods, %d with this-accesses, %d classes, %d fields, %.0fs",
                methods, used, classes, fields, (System.nanoTime() - start) / 1e9));
    }
}
