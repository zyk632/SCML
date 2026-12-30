import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import openapiTS, { astToString } from "openapi-typescript";

const source = process.env.SCML_OPENAPI_URL || "http://127.0.0.1:8790/openapi.json";
const outputUrl = new URL("../src/api/types.gen.ts", import.meta.url);
const outputPath = fileURLToPath(outputUrl);
const checkOnly = process.argv.includes("--check");
const generated = astToString(await openapiTS(source));

if (checkOnly) {
  let current = "";
  try {
    current = await readFile(outputPath, "utf8");
  } catch {
    // 统一走下面的漂移错误，不把“文件不存在”误报成接口请求失败。
  }
  if (current !== generated) {
    console.error("OpenAPI 类型已漂移，请先运行 npm run typegen。");
    process.exit(1);
  }
  console.log("OpenAPI 类型与后端契约一致。");
} else {
  await writeFile(outputPath, generated, "utf8");
  console.log(`已生成 ${outputPath}`);
}
