// Writes every user-defined function and label name (plus user-set signatures and plate
// comments) to a symbol database TSV, sorted by address: the inverse of ImportSymbols.java.
// Use after naming things by hand in the Ghidra GUI, then commit the file.
// Script argument: output .tsv path.
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.CodeUnit;
import ghidra.program.model.listing.Function;
import ghidra.program.model.symbol.*;
import java.io.PrintWriter;
import java.util.*;

public class ExportSymbols extends GhidraScript {
    static String oneLine(String s) {
        return s == null ? "" : s.replace("\t", " ").replace("\r", "").replace("\n", " | ").trim();
    }

    @Override
    public void run() throws Exception {
        String out = getScriptArgs()[0];
        TreeMap<Long, String> rows = new TreeMap<>();
        SymbolIterator it = currentProgram.getSymbolTable().getAllSymbols(true);
        while (it.hasNext()) {
            Symbol s = it.next();
            if (s.getSource() != SourceType.USER_DEFINED) continue;
            SymbolType t = s.getSymbolType();
            if (t != SymbolType.FUNCTION && t != SymbolType.LABEL) continue;
            // Ghidra's decompiler call-site override markers are not names.
            if (t == SymbolType.LABEL && s.getParentNamespace().getName().equals("override") && s.getName().startsWith("prt_")) continue;
            String sig = "", flags = "";
            if (t == SymbolType.FUNCTION) {
                Function f = (Function) s.getObject();
                if (f.getSignatureSource() == SourceType.USER_DEFINED) sig = f.getSignature().getPrototypeString();
                List<String> fl = new ArrayList<>();
                if (f.hasNoReturn()) fl.add("noreturn");
                if (f.getTags().stream().anyMatch(t -> t.getName().equals("STATIC"))) fl.add("static");
                flags = String.join(",", fl);
            }
            String comment = oneLine(getPlateComment(s.getAddress()));
            rows.put(s.getAddress().getOffset() * 2 + (t == SymbolType.FUNCTION ? 0 : 1),
                    (String.format("%08X\t%s\t%s\t%s\t%s\t%s", s.getAddress().getOffset(),
                            t == SymbolType.FUNCTION ? "func" : "label", s.getName(true), oneLine(sig), comment, flags))
                            .replaceAll("\t+$", ""));
        }
        try (PrintWriter w = new PrintWriter(out)) {
            w.println("# Hand-made names for Minecraft: Xbox 360 Edition TU75 (default.xex 0.0.80.1).");
            w.println("# Applied by tools/ghidra_scripts/ImportSymbols.java; regenerate with ExportSymbols.java.");
            w.println("address\tkind\tname\tsignature\tcomment\tflags");
            for (String r : rows.values()) w.println(r);
        }
        println("symbols: exported " + rows.size() + " entries to " + out);
    }
}
