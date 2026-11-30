// Check free names in the emitted driver, not property names, strings or comments.
const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");

const filename = path.resolve("capture_driver.js");
// Firefox supplies chrome; the other globals come from the harness manifest.
const text = "var chrome, SACommentCapture, SAAcquisition;\n" + fs.readFileSync(0, "utf8");
const options = { allowJs: true, checkJs: true, noEmit: true, types: [], target: ts.ScriptTarget.ES2022 };
const host = ts.createCompilerHost(options);
const getFile = host.getSourceFile.bind(host);
host.getSourceFile = (name, ...args) => name === filename
  ? ts.createSourceFile(name, text, options.target, true, ts.ScriptKind.JS)
  : getFile(name, ...args);
const program = ts.createProgram([filename], options, host);
const source = program.getSourceFile(filename);
// Only missing bindings (including shorthand and suggested names), not JS type inference.
const missing = new Set(program.getSemanticDiagnostics(source)
  .filter(d => [2304, 2552, 18004, 2580, 2591].includes(d.code))
  .map(d => source.text.slice(d.start, d.start + d.length)));
if (missing.size) {
  console.error("Missing driver bindings: " + [...missing].sort().join(", ") +
    ". Include the background helper or supply an explicit harness stub.");
  process.exitCode = 1;
}
