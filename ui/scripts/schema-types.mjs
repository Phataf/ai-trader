// Shared generator: TypeScript types from a folder of exported JSON schemas (never edited here).
// `check: true` fails when the committed file is stale.
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { compile } from "json-schema-to-typescript";

export async function generate({ schemaDir, outFile, title, banner, regenerate, check, printWidth = 120 }) {
  const defs = {};
  const roots = {};
  for (const file of readdirSync(schemaDir)
    .filter((f) => f.endsWith(".schema.json"))
    .sort()) {
    const schema = JSON.parse(readFileSync(`${schemaDir}/${file}`, "utf8"));
    const name = file.replace(".schema.json", "");
    for (const [key, value] of Object.entries(schema.$defs ?? {})) {
      const known = defs[key];
      if (known && JSON.stringify(known) !== JSON.stringify(value)) {
        throw new Error(`Conflicting definition ${key} in ${file}`);
      }
      defs[key] = value;
    }
    const { $defs: _ignored, ...body } = schema;
    roots[name] = body;
  }
  for (const [name, body] of Object.entries(roots)) {
    if (defs[name] && JSON.stringify(defs[name]) !== JSON.stringify(body)) {
      throw new Error(`Root schema ${name} differs from a nested definition of the same name`);
    }
    defs[name] = body;
  }

  const combined = {
    title,
    type: "object",
    additionalProperties: false,
    properties: Object.fromEntries(Object.keys(roots).map((n) => [n, { $ref: `#/$defs/${n}` }])),
    $defs: defs,
  };

  const ts = await compile(combined, title, {
    bannerComment: banner,
    additionalProperties: false,
    unreachableDefinitions: true,
    declareExternallyReferenced: true,
    format: true,
    style: { semi: true, singleQuote: false, printWidth },
  });

  if (check) {
    let current = "";
    try {
      current = readFileSync(outFile, "utf8");
    } catch {
      current = "";
    }
    if (current !== ts) {
      console.error(`${outFile} is stale: run \`${regenerate}\`.`);
      process.exit(1);
    }
    console.log(`${title}: types are up to date.`);
  } else {
    writeFileSync(outFile, ts);
    console.log(`Wrote ${outFile}`);
  }
}
