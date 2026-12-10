import {build} from "esbuild";
import {readFile, readdir, writeFile} from "node:fs/promises";

const output = "frontend/dashboard/app.js";
const result = await build({
  entryPoints: ["frontend/dashboard/src/app.jsx"],
  outfile: output, bundle: true, format: "esm", jsx: "automatic",
  minify: true, legalComments: "eof", metafile: true,
  banner: {js: "/*! Novex web client. Third-party notices: /assets/dashboard/NOTICE.txt */"}
});

const packages = new Set();
for (const [file, info] of Object.entries(result.metafile.outputs[output].inputs)) {
  const match = /^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//.exec(file);
  if (match && info.bytesInOutput > 0) packages.add(match[1]);
}
const notices = [];
for (const dir of [...packages].sort()) {
  const pkg = JSON.parse(await readFile(dir + "/package.json", "utf8"));
  const license = (await readdir(dir)).find(f => /^licen[cs]e(?:\.(?:txt|md))?$/i.test(f));
  if (!license) throw Error("Missing license text for " + pkg.name);
  const text = await readFile(dir + "/" + license, "utf8");
  notices.push(pkg.name + " " + pkg.version + "\n\n" + text.trim().replace(/\r\n/g, "\n"));
}
await writeFile("frontend/dashboard/NOTICE.txt", notices.join("\n\n--------------------\n\n") + "\n");
