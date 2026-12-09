// Pre-analysis script: turns on XEXLoaderWV's RTTI analyzer, which is off by default.
// The game ships MSVC RTTI for ~2800 classes; this recovers their names and vtables.
//@category MCX
import ghidra.app.script.GhidraScript;

public class EnableXexAnalyzers extends GhidraScript {
    @Override
    public void run() throws Exception {
        setAnalysisOption(currentProgram, "XEX RTTI Analyzer", "true");
        println("enabled: XEX RTTI Analyzer");
    }
}
