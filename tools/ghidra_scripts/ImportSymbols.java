// Applies the hand-made symbol database (symbols/*.tsv) to the program.
// Columns: address, kind (func | label), name (Namespace::Name, '::' separated), signature
// (optional C prototype; the function's name in it is ignored), comment (optional, becomes
// the plate comment). Lines starting with '#' and blank lines are skipped.
// Names from the database win over analysis names; namespaces that already exist as classes
// stay classes, new ones are created as plain namespaces unless the entry ends in a
// constructor/destructor name for them. Run last in the pipeline.
// Script arguments: one or more .tsv paths.
//@category MCX
import ghidra.app.cmd.function.ApplyFunctionSignatureCmd;
import ghidra.app.script.GhidraScript;
import ghidra.app.util.parser.FunctionSignatureParser;
import ghidra.program.model.address.Address;
import ghidra.program.model.data.FunctionDefinitionDataType;
import ghidra.program.model.listing.CodeUnit;
import ghidra.program.model.listing.Function;
import ghidra.program.model.symbol.*;
import java.nio.file.*;
import java.util.*;

public class ImportSymbols extends GhidraScript {
    SymbolTable st;

    Namespace namespaceFor(List<String> path) throws Exception {
        Namespace parent = currentProgram.getGlobalNamespace();
        for (String part : path) {
            Namespace ns = st.getNamespace(part, parent);
            if (ns == null) ns = st.createNameSpace(parent, part, SourceType.USER_DEFINED);
            parent = ns;
        }
        return parent;
    }

    @Override
    public void run() throws Exception {
        st = currentProgram.getSymbolTable();
        int funcs = 0, labels = 0, sigs = 0, errors = 0;
        for (String file : getScriptArgs()) {
            int lineNo = 0;
            for (String line : Files.readAllLines(Path.of(file))) {
                lineNo++;
                if (line.isBlank() || line.startsWith("#") || line.startsWith("address\t")) continue;
                String[] c = line.split("\t", -1);
                String where = file + ":" + lineNo;
                try {
                    Address a = toAddr(Long.parseLong(c[0].replaceFirst("^0x", ""), 16));
                    String kind = c[1];
                    List<String> path = new ArrayList<>(Arrays.asList(c[2].split("::")));
                    String name = path.remove(path.size() - 1);
                    Namespace ns = namespaceFor(path);
                    String sig = c.length > 3 ? c[3].trim() : "";
                    String comment = c.length > 4 ? c[4].trim() : "";
                    if (kind.equals("func")) {
                        Function f = getFunctionAt(a);
                        if (f == null) {
                            if (getInstructionAt(a) == null) disassemble(a);
                            f = createFunction(a, null);
                        }
                        if (f == null) throw new IllegalStateException("cannot create function");
                        f.setParentNamespace(ns);
                        f.setName(name, SourceType.USER_DEFINED);
                        if (!sig.isEmpty()) {
                            FunctionDefinitionDataType def = new FunctionSignatureParser(
                                    currentProgram.getDataTypeManager(), null).parse(f.getSignature(), sig);
                            def.setName(name);
                            if (new ApplyFunctionSignatureCmd(a, def, SourceType.USER_DEFINED).applyTo(currentProgram, monitor)) sigs++;
                            else throw new IllegalStateException("signature not applied: " + sig);
                            f.setName(name, SourceType.USER_DEFINED);
                        }
                        funcs++;
                    } else if (kind.equals("label")) {
                        Symbol s = st.createLabel(a, name, ns, SourceType.USER_DEFINED);
                        s.setPrimary();
                        labels++;
                    } else {
                        throw new IllegalArgumentException("unknown kind " + kind);
                    }
                    if (!comment.isEmpty()) setPlateComment(a, comment);
                } catch (Exception ex) {
                    errors++;
                    printerr("symbols: " + where + ": " + ex.getMessage());
                }
            }
        }
        println(String.format("symbols: applied %d functions (%d signatures), %d labels, %d errors", funcs, sigs, labels, errors));
        if (errors > 0) throw new IllegalStateException(errors + " symbol entries failed");
    }
}
