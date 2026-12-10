// Names the MSVC PowerPC prologue/epilogue helpers by their instruction pattern:
//   __savegprlr_N  chain of "std rN,-off(r1)" ... "stw r12,-0x8(r1); blr"
//   __restgprlr_N  chain of "ld rN,-off(r1)" ... "lwz r12,-0x8(r1); mtspr LR,r12; blr"
//   __savefpr_N    chain of "stfd fN,-off(r12)" ... "blr"
//   __restfpr_N    chain of "lfd fN,-off(r12)" ... "blr"
// Every entry point of a chain is a separate callee (saving from register N up), so each gets
// its own function. Thousands of functions call these; naming them clears a lot of noise.
// Only placeholder names are replaced.
//@category MCX
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.SourceType;
import java.util.regex.*;

public class NameRuntimeHelpers extends GhidraScript {
    static final Pattern PLACEHOLDER = Pattern.compile("(Function|FUN)_[0-9A-Fa-f]{8}");
    static final Pattern GPR = Pattern.compile("(std|ld) r(\\d+),-0x[0-9a-f]+\\(r1\\)");
    static final Pattern FPR = Pattern.compile("(stfd|lfd) f(\\d+),-0x[0-9a-f]+\\(r12\\)");

    int named = 0, chains = 0;

    // Walk a chain starting at a, collecting entries while instructions match the pattern
    // with consecutive register numbers; returns true if it ends in the expected tail.
    boolean nameChain(Address a, Pattern p, String store, String prefix) throws Exception {
        java.util.List<Address> entries = new java.util.ArrayList<>();
        java.util.List<Integer> regs = new java.util.ArrayList<>();
        Instruction in = getInstructionAt(a);
        int expect = -1;
        while (in != null) {
            Matcher m = p.matcher(in.toString());
            if (!m.matches() || !m.group(1).equals(store)) break;
            int r = Integer.parseInt(m.group(2));
            if (expect != -1 && r != expect) return false;
            entries.add(in.getAddress());
            regs.add(r);
            expect = r + 1;
            in = in.getNext();
        }
        if (entries.size() < 4 || expect != 32 || in == null) return false;
        // tail check
        String t = in.toString();
        boolean ok = switch (prefix) {
            case "__savegprlr_" -> t.equals("stw r12,-0x8(r1)");
            case "__restgprlr_" -> t.equals("lwz r12,-0x8(r1)");
            default -> t.equals("blr");
        };
        if (!ok) return false;
        chains++;
        for (int i = 0; i < entries.size(); i++) {
            Address e = entries.get(i);
            Function f = getFunctionAt(e);
            if (f == null) f = createFunction(e, null);
            if (f == null) continue;
            if (!PLACEHOLDER.matcher(f.getName()).matches()) continue;
            f.setName(prefix + regs.get(i), SourceType.ANALYSIS);
            named++;
        }
        return true;
    }

    @Override
    public void run() throws Exception {
        InstructionIterator it = currentProgram.getListing().getInstructions(true);
        java.util.Set<Address> seen = new java.util.HashSet<>();
        while (it.hasNext()) {
            Instruction in = it.next();
            String s = in.toString();
            Address a = in.getAddress();
            if (seen.contains(a)) continue;
            if (s.startsWith("std r14,-") && s.endsWith("(r1)")) nameChain(a, GPR, "std", "__savegprlr_");
            else if (s.startsWith("ld r14,-") && s.endsWith("(r1)")) nameChain(a, GPR, "ld", "__restgprlr_");
            else if (s.startsWith("stfd f14,-") && s.endsWith("(r12)")) nameChain(a, FPR, "stfd", "__savefpr_");
            else if (s.startsWith("lfd f14,-") && s.endsWith("(r12)")) nameChain(a, FPR, "lfd", "__restfpr_");
        }
        println(String.format("helpers: %d save/restore chains, %d entry points named", chains, named));
    }
}
