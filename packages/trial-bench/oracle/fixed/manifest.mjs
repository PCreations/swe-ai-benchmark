import { readdirSync, readFileSync, writeFileSync } from 'node:fs'
const out = {}
for (const f of readdirSync(new URL('../cases', import.meta.url)).filter((f) => /^T\d{3}\.cases\.ts$/.test(f)).sort()) {
  const src = readFileSync(new URL(`../cases/${f}`, import.meta.url), 'utf8')
  const items = []
  const re = /test\(\s*(['"`])(.+?)\1\s*,[^]*?(?=\ntest\(|$)/g
  for (const m of src.matchAll(re)) {
    const retired = m[0].match(/retiredBy\(\s*['"`](T\d{3})['"`]\s*\)/)
    const from = m[0].match(/judgedFrom\(\s*['"`](T\d{3})['"`]\s*\)/)
    items.push({ title: m[2].replace(/\\(['"`\\])/g, '$1'), retiredBy: retired ? retired[1] : null, judgedFrom: from ? from[1] : null })
  }
  out[f.slice(0, 4)] = items
}
writeFileSync(new URL('../manifest.json', import.meta.url), JSON.stringify(out, null, 1))
console.log(Object.values(out).reduce((n, a) => n + a.length, 0), 'scenarios')
