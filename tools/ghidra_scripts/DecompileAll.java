// Decompiles every function in the program to C with Ghidra's parallel decompiler and
// writes the result under an output directory (git-ignored: this is the game's code):
//   <out>/classes/<Namespace path>.c   functions inside a class or namespace
//   <out>/global/<64 KB page>.c        functions in the global namespace, by address
//   <out>/failures.tsv                 functions that failed or timed out, with the reason
//   <out>/summary.txt                  counts
// Script arguments: output directory, optional per-function timeout in seconds (default 120),
// optional "only-failed=<failures.tsv>" to retry just the functions listed there.
//@category MCX
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileOptions;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.decompiler.parallel.DecompileConfigurer;
import ghidra.app.decompiler.parallel.DecompilerCallback;
import ghidra.app.decompiler.parallel.ParallelDecompiler;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.Function;
import ghidra.program.model.symbol.Namespace;
import java.io.PrintWriter;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

public class DecompileAll extends GhidraScript {
    record Result(Function f, String code, String error) {}

    static String fileKey(Function f) {
        Namespace ns = f.getParentNamespace();
        if (ns == null || ns.isGlobal())
            return "global/" + String.format("%08X", f.getEntryPoint().getOffset() & ~0xFFFFL);
        String path = ns.getName(true).replace("::", "/");
        // keep file names sane: templates and odd characters
        path = path.replaceAll("[<>:\"|?*,\\s]", "_");
        if (path.length() > 180) path = path.substring(0, 160) + "_" + Integer.toHexString(path.hashCode());
        return "classes/" + path;
    }

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        Path out = Path.of(args[0]);
        int timeout = args.length > 1 && !args[1].startsWith("only-failed=") ? Integer.parseInt(args[1]) : 120;
        Set<Long> only = null;
        for (String a : args)
            if (a.startsWith("only-failed=")) {
                only = new HashSet<>();
                for (String l : Files.readAllLines(Path.of(a.substring("only-failed=".length()))))
                    if (!l.isBlank() && !l.startsWith("address")) only.add(Long.parseLong(l.split("\t")[0], 16));
            }

        List<Function> funcs = new ArrayList<>();
        for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
            if (f.isExternal() || f.isThunk() && f.getBody().getNumAddresses() <= 4) continue;
            if (only != null && !only.contains(f.getEntryPoint().getOffset())) continue;
            funcs.add(f);
        }
        println("decompile: " + funcs.size() + " functions, timeout " + timeout + "s");

        DecompileConfigurer cfg = d -> {
            DecompileOptions o = new DecompileOptions();
            o.grabFromProgram(currentProgram);
            // A handful of huge functions (tens of KB of code) exceed the default 50 MB result
            // buffer and the default instruction limit.
            o.setMaxPayloadMBytes(1024);
            o.setMaxInstructions(1_000_000);
            d.setOptions(o);
            d.toggleCCode(true);
            d.toggleSyntaxTree(true);
            d.setSimplificationStyle("decompile");
        };
        // Honour the configured thread limit (cpu.core.override, set from MCX_GHIDRA_THREADS):
        // each worker runs its own native decompiler process, so this bounds CPU and memory.
        String limit = System.getProperty("cpu.core.override");
        if (limit != null && !limit.isBlank()) {
            int n = Math.max(1, Integer.parseInt(limit.trim()));
            generic.concurrent.GThreadPool.getSharedThreadPool("Parallel Decompiler").setMaxThreadCount(n);
            println("decompile: limited to " + n + " threads");
        }
        AtomicInteger done = new AtomicInteger();
        long start = System.nanoTime();
        DecompilerCallback<Result> cb = new DecompilerCallback<>(currentProgram, cfg) {
            @Override
            public Result process(DecompileResults r, ghidra.util.task.TaskMonitor m) {
                int n = done.incrementAndGet();
                if (n % 2000 == 0)
                    println(String.format("decompile: %d/%d (%.0fs)", n, funcs.size(), (System.nanoTime() - start) / 1e9));
                Function f = r.getFunction();
                if (r.decompileCompleted() && r.getDecompiledFunction() != null)
                    return new Result(f, r.getDecompiledFunction().getC(), null);
                String err = r.getErrorMessage();
                if (r.isTimedOut()) err = "timeout";
                return new Result(f, null, err == null || err.isBlank() ? "unknown" : err.replaceAll("\\s+", " ").trim());
            }
        };
        cb.setTimeout(timeout);
        List<Result> results;
        try {
            results = new ArrayList<>(ParallelDecompiler.decompileFunctions(cb, funcs, monitor));
        } finally {
            cb.dispose();
        }

        // Fallback: functions that crash the native decompiler are retried one at a time with
        // "eliminate unreachable code" off, which avoids a decompiler bug hit by at least one
        // TU75 function. Output from the fallback says so in its header comment.
        int fallback = 0;
        for (int i = 0; i < results.size(); i++) {
            Result r = results.get(i);
            if (r == null || r.code() != null || !r.error().contains("process died")) continue;
            DecompInterface d = new DecompInterface();
            try {
                DecompileOptions o = new DecompileOptions();
                o.grabFromProgram(currentProgram);
                o.setMaxPayloadMBytes(1024);
                o.setMaxInstructions(1_000_000);
                o.setEliminateUnreachable(false);
                d.setOptions(o);
                d.toggleCCode(true);
                d.toggleSyntaxTree(true);
                d.setSimplificationStyle("decompile");
                d.openProgram(currentProgram);
                DecompileResults dr = d.decompileFunction(r.f(), timeout, monitor);
                if (dr.decompileCompleted() && dr.getDecompiledFunction() != null) {
                    results.set(i, new Result(r.f(),
                            "// (decompiled with unreachable-code elimination off: the default crashes the decompiler)\n"
                                    + dr.getDecompiledFunction().getC(), null));
                    fallback++;
                }
            } finally {
                d.dispose();
            }
        }
        if (fallback > 0) println("decompile: " + fallback + " function(s) recovered with the fallback options");

        Map<String, TreeMap<Long, String>> files = new TreeMap<>();
        List<Result> failed = new ArrayList<>();
        for (Result r : results) {
            if (r == null) continue;
            if (r.code() == null) { failed.add(r); continue; }
            files.computeIfAbsent(fileKey(r.f()), k -> new TreeMap<>())
                    .put(r.f().getEntryPoint().getOffset(),
                            "// " + r.f().getName(true) + " @ " + r.f().getEntryPoint() + "\n" + r.code());
        }
        if (only == null) {
            // full run: replace previous output
            if (Files.exists(out.resolve("classes")) || Files.exists(out.resolve("global")))
                try (var w = Files.walk(out)) {
                    // keep a local git history of the output (out/.git) intact
                    w.sorted(Comparator.reverseOrder())
                            .filter(p -> !p.equals(out) && !out.relativize(p).toString().startsWith(".git"))
                            .forEach(p -> p.toFile().delete());
                }
        }
        Files.createDirectories(out);
        for (Map.Entry<String, TreeMap<Long, String>> e : files.entrySet()) {
            Path p = out.resolve(e.getKey() + ".c");
            Files.createDirectories(p.getParent());
            StringBuilder sb = new StringBuilder();
            for (String c : e.getValue().values()) sb.append(c).append('\n');
            if (only != null && Files.exists(p))
                Files.writeString(p, sb.toString(), StandardOpenOption.APPEND);
            else
                Files.writeString(p, sb.toString());
        }
        failed.sort(Comparator.comparing(r -> r.f().getEntryPoint()));
        try (PrintWriter w = new PrintWriter(out.resolve(only == null ? "failures.tsv" : "failures_retry.tsv").toFile())) {
            w.println("address\tname\tsize\terror");
            for (Result r : failed)
                w.printf("%08X\t%s\t%d\t%s%n", r.f().getEntryPoint().getOffset(), r.f().getName(true),
                        r.f().getBody().getNumAddresses(), r.error());
        }
        int ok = results.size() - failed.size();
        String summary = String.format("decompile: %d functions, %d decompiled (%.2f%%), %d failed, %d files, %.0fs",
                funcs.size(), ok, 100.0 * ok / Math.max(1, funcs.size()), failed.size(), files.size(),
                (System.nanoTime() - start) / 1e9);
        Files.writeString(out.resolve(only == null ? "summary.txt" : "summary_retry.txt"), summary + "\n");
        println(summary);
    }
}
