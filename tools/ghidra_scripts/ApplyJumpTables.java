// Applies jump-table overrides from a TSV (columns: function, switch instruction, first target,
// end of targets (exclusive), comment): every instruction in [first, end) becomes a possible
// target of the computed branch. Used where the decompiler cannot bound a computed jump on its
// own and fails; with all candidate targets the function decompiles, possibly with extra cases.
// Script argument: the TSV path.
//@category MCX
import ghidra.app.cmd.function.CreateFunctionCmd;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.pcode.JumpTable;
import java.nio.file.*;
import java.util.ArrayList;

public class ApplyJumpTables extends GhidraScript {
    @Override
    public void run() throws Exception {
        int applied = 0;
        for (String line : Files.readAllLines(Path.of(getScriptArgs()[0]))) {
            if (line.isBlank() || line.startsWith("#") || line.startsWith("function\t")) continue;
            String[] c = line.split("\t", -1);
            Function f = getFunctionAt(toAddr(Long.parseLong(c[0], 16)));
            if (f == null) throw new IllegalStateException("no function at " + c[0]);
            ArrayList<Address> targets = new ArrayList<>();
            for (long a = Long.parseLong(c[2], 16); a < Long.parseLong(c[3], 16); a += 4) {
                Address ad = toAddr(a);
                if (getInstructionAt(ad) == null) disassemble(ad);
                targets.add(ad);
            }
            new JumpTable(toAddr(Long.parseLong(c[1], 16)), targets, true, 0).writeOverride(f);
            CreateFunctionCmd.fixupFunctionBody(currentProgram, f, monitor);
            applied++;
        }
        println("jumptables: " + applied + " overrides applied");
    }
}
