#!/usr/bin/env node
// Point d'entrée de l'application (protocole bench.platform/1) : `node candidate.mjs`.
import { startPlatform } from './src/app/main.mjs'

await startPlatform({ env: process.env, input: process.stdin, output: process.stdout, errors: process.stderr })
