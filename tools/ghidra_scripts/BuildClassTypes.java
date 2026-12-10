// Gives the decompiler typed classes and vtables, so virtual calls read as
// this->vtbl->setSoundType(...) instead of (**(code **)(*p + 0x44))(...).
//  - one structure <Class>_vtbl per class with a primary vtable, a field per slot named after
//    the slot's function (all fields share one variadic function-pointer type, so the
//    decompiler keeps the arguments it infers at each call)
//  - the class's own structure (Ghidra's class struct for the namespace) gets `vtbl` at 0
//  - methods of the class (functions in its namespace) whose signature is still the default
//    get the __thiscall convention, so `this` is typed as a pointer to the class structure
// Run after every naming step, so field names match the final function names.
// Needs the __thiscall prototype added by tools/cspec/add_thiscall.py.
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.data.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.*;
import java.util.*;

public class BuildClassTypes extends GhidraScript {
    static final CategoryPath CAT = new CategoryPath("/MCX/vtables");

    Memory mem;

    boolean isCode(Address a) {
        MemoryBlock b = mem.getBlock(a);
        return b != null && b.isExecute() && (a.getOffset() & 3) == 0;
    }

    static String typeName(GhidraClass c) {
        return c.getName(true).replace("::", "__").replaceAll("[^A-Za-z0-9_]", "_") + "_vtbl";
    }

    @Override
    public void run() throws Exception {
        mem = currentProgram.getMemory();
        DataTypeManager dtm = currentProgram.getDataTypeManager();
        SymbolTable st = currentProgram.getSymbolTable();

        FunctionDefinitionDataType vcall = new FunctionDefinitionDataType(new CategoryPath("/MCX"), "vcall_t", dtm);
        vcall.setReturnType(Undefined4DataType.dataType);
        vcall.setVarArgs(true);
        DataType vcallPtr = new PointerDataType(dtm.addDataType(vcall, DataTypeConflictHandler.REPLACE_HANDLER), dtm);

        // primary vtables and their extent
        Map<GhidraClass, Address> primary = new LinkedHashMap<>();
        Set<Long> starts = new HashSet<>();
        SymbolIterator it = st.getAllSymbols(true);
        while (it.hasNext()) {
            Symbol s = it.next();
            if (!(s.getParentNamespace() instanceof GhidraClass c)) continue;
            String n = s.getName();
            if (n.startsWith("vftable")) starts.add(s.getAddress().getOffset());
            if (n.equals("vftable")) primary.put(c, s.getAddress());
        }

        int vtbls = 0, classes = 0, thiscalls = 0, typed = 0;
        for (Map.Entry<GhidraClass, Address> e : primary.entrySet()) {
            monitor.checkCancelled();
            GhidraClass c = e.getKey();
            Address v = e.getValue();
            StructureDataType vt = new StructureDataType(CAT, typeName(c), 0, dtm);
            Set<String> used = new HashSet<>();
            for (int i = 0; ; i++) {
                Address slot = v.add(4L * i);
                if (i > 0 && starts.contains(slot.getOffset())) break;
                Address target = toAddr(mem.getInt(slot) & 0xFFFFFFFFL);
                if (!isCode(target)) break;
                Function f = getFunctionAt(target);
                String name = f == null ? "slot_" + i : f.getName();
                if (!used.add(name)) name = name + "_" + i;
                // a function with a real signature (prototype or symbol database) gets a typed
                // field, so calls through the vtable see its parameter and return types
                DataType fieldType = vcallPtr;
                if (f != null && f.getSignatureSource() != SourceType.DEFAULT) {
                    FunctionDefinitionDataType def = new FunctionDefinitionDataType(f.getSignature(), dtm);
                    def.setCategoryPath(new CategoryPath("/MCX/vfuncs"));
                    def.setName(typeName(c).replace("_vtbl", "") + "__" + name.replaceAll("[^A-Za-z0-9_]", "_"));
                    fieldType = new PointerDataType(dtm.addDataType(def, DataTypeConflictHandler.REPLACE_HANDLER), dtm);
                    typed++;
                }
                vt.add(fieldType, 4, name, null);
            }
            if (vt.getNumComponents() == 0) continue;
            DataType vtType = dtm.addDataType(vt, DataTypeConflictHandler.REPLACE_HANDLER);
            vtbls++;

            Structure cs = VariableUtilities.findOrCreateClassStruct(c, dtm);
            DataType vtPtr = new PointerDataType(vtType, dtm);
            if (cs.isNotYetDefined() || cs.getLength() == 0) {
                cs.add(vtPtr, 4, "vtbl", null);
            } else {
                cs.replaceAtOffset(0, vtPtr, 4, "vtbl", null);
            }
            classes++;

            for (Symbol s : st.getSymbols(c)) {
                if (s.getSymbolType() != SymbolType.FUNCTION) continue;
                Function f = (Function) s.getObject();
                if (f.getSignatureSource() != SourceType.DEFAULT) continue;
                if (f.getTags().stream().anyMatch(t -> t.getName().equals("STATIC"))) continue;  // static member
                if ("__thiscall".equals(f.getCallingConventionName())) continue;
                f.setCallingConvention("__thiscall");
                thiscalls++;
            }
        }
        println(String.format("types: %d vtable structures, %d class structures, %d methods set to __thiscall, %d typed vtable fields",
                vtbls, classes, thiscalls, typed));
    }
}
