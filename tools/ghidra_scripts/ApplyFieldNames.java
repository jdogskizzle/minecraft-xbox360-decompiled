// Applies symbols/tu75_fields.tsv (class, offset, name) to the class structures, in the class and
// in every class whose chain of first (primary) bases leads to it. Only placeholder fields
// (field_0x.., or not yet laid out) are renamed.
// Script arguments: fields.tsv rtti_classes.tsv
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.program.model.data.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import java.nio.file.*;
import java.util.*;

public class ApplyFieldNames extends GhidraScript {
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
        // class -> classes whose first base it is
        Map<String, List<String>> derived = new HashMap<>();
        for (String line : Files.readAllLines(Path.of(getScriptArgs()[1]))) {
            String[] c = line.split("\t", -1);
            if (c.length < 2 || c[0].equals("class") || c[1].isBlank()) continue;
            String first = c[1].split(", ")[0].trim();
            derived.computeIfAbsent(first, k -> new ArrayList<>()).add(c[0]);
        }
        DataTypeManager dtm = currentProgram.getDataTypeManager();
        SymbolTable st = currentProgram.getSymbolTable();
        int named = 0, skipped = 0;
        for (String line : Files.readAllLines(Path.of(getScriptArgs()[0]))) {
            if (line.isBlank() || line.startsWith("#")) continue;
            String[] c = line.split("\t");
            int offset = Integer.decode(c[1]);
            Deque<String> todo = new ArrayDeque<>(List.of(c[0]));
            Set<String> seen = new HashSet<>();
            while (!todo.isEmpty()) {
                String name = todo.pop();
                if (!seen.add(name)) continue;
                todo.addAll(derived.getOrDefault(name, List.of()));
                Namespace ns = currentProgram.getGlobalNamespace();
                for (String part : scopes(name)) ns = ns == null ? null : st.getNamespace(part, ns);
                if (!(ns instanceof GhidraClass cls)) continue;
                Structure s = VariableUtilities.findExistingClassStruct(cls, dtm);
                if (s == null || offset >= s.getLength()) continue;
                DataTypeComponent at = s.getComponentContaining(offset);
                if (at == null || at.getOffset() != offset) { skipped++; continue; }
                String old = at.getFieldName();
                if (c[2].equals(old)) continue;
                if (old != null && !old.startsWith("field_")) { skipped++; continue; }
                try {
                    if (at.getDataType() == DataType.DEFAULT)
                        s.replaceAtOffset(offset, Undefined.getUndefinedDataType(1), 1, c[2], null);
                    else at.setFieldName(c[2]);
                    named++;
                } catch (Exception e) {
                    skipped++;
                }
            }
        }
        println("fields: " + named + " named, " + skipped + " skipped");
    }
}
