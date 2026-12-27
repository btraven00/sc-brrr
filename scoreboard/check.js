// node scoreboard/check.js: the page's version comparison, size parsing and power-law fit
const assert = require("assert"), fs = require("fs");
const src = fs.readFileSync(__dirname + "/index.html", "utf8").match(/\/\/ scoreboard\/check\.js[^]*?\/\/ end of check/)[0];
const { newer, latest, fit, linfit, cellsOf, coldParts } = new Function(src + "\nreturn { newer, latest, fit, linfit, cellsOf, coldParts };")();

assert(newer("0.1.10", "0.1.9") && newer("0.10.0", "0.9.9") && !newer("0.1.9", "0.1.10") && !newer("1.0.0", "1.0.0"));
const e = (version, size, host = "h", baseline = false) => ({ entry: "a/x", dataset: "d", plan: "p", version, size, host, baseline });
const rows = [e("0.1.9", "10k"), e("0.1.9", "50k"), e("0.1.10", "10k"), e("0.1.9", "10k", "other"), e("16 runs", "10k", "b", true), e("15 runs", "50k", "b", true)];
assert.deepStrictEqual(latest(rows), rows.slice(2));   // no 50k from 0.1.9; the other host keeps its own latest

const f = fit([1e4, 5e4, 1e5].map(n => ({ n, t: 3e-4 * n ** 1.2 })));
assert(Math.abs(f.b - 1.2) < 1e-9 && f.resid < 1e-9 && Math.abs(f.at(2e4) / (3e-4 * 2e4 ** 1.2) - 1) < 1e-9);
const m = linfit([1e4, 5e4, 1e5].map(n => ({ n, t: 800 + 0.03 * n })));
assert(Math.abs(m.b - 0.03) < 1e-9 && Math.abs(m.m0 - 800) < 1e-6 && m.resid < 1e-9);
assert(fit([{ n: 1, t: 1 }, { n: 1, t: 2 }, { n: 2, t: 2 }]) === null);   // 3 points, 2 sizes
assert.deepStrictEqual(["10k", "50k_s2", "1.5M"].map(cellsOf), [1e4, 5e4, 1.5e6]);
const parts = (time_to_result, warmup, walltime) => coldParts({ time_to_result, warmup, walltime }).map(p => p[1]);
assert.deepStrictEqual(parts(30, 25, 5), [5, 20, 5]);
assert.deepStrictEqual(parts(10, 4, 5), [6, 0, 4]);   // the first run was the faster one: nothing extra, same total
console.log("ok");
