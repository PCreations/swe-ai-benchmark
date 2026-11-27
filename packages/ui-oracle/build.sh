#!/usr/bin/env bash
# Builds the UI oracle (dist/) and the reference UI (acceptance/reference-ui/dist). `pnpm build` at the root first.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
node ../../node_modules/typescript/bin/tsc -p .
cd ../../acceptance/reference-ui
[ -d node_modules ] || npm install --no-audit --no-fund
npm run build
