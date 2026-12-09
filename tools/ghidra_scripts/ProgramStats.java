// Prints a summary of the analysed program: function counts, naming coverage, RTTI classes.
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import java.util.*;

public class ProgramStats extends GhidraScript {
    @Override
    public void run() throws Exception {
        int total = 0, named = 0, thunks = 0;
        for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
            total++;
            if (f.isThunk()) thunks++;
            if (f.getSymbol().getSource() != SourceType.DEFAULT) named++;
        }
        Set<String> classes = new TreeSet<>();
        SymbolTable st = currentProgram.getSymbolTable();
        Iterator<GhidraClass> it = st.getClassNamespaces();
        while (it.hasNext()) classes.add(it.next().getName(true));
        int vtables = 0;
        for (Symbol s : st.getAllSymbols(true)) if (s.getName().startsWith("vftable") || s.getName().equals("`vftable'")) vtables++;
        println(String.format("functions=%d named=%d thunks=%d classes=%d vftables=%d", total, named, thunks, classes.size(), vtables));
        int shown = 0;
        for (String c : classes) { if (shown++ < 40) println("class " + c); }
    }
}
