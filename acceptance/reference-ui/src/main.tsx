import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { App } from './App'
import type { Carte, Reglages } from './carte'

async function demarrer(): Promise<void> {
  const racine = createRoot(document.getElementById('root') as HTMLElement)
  try {
    const [carte, reglages] = await Promise.all([
      fetch('/app/ui-map.json').then((r) => r.json() as Promise<Carte>),
      fetch('/app/config.json').then((r) => r.json() as Promise<Reglages>).catch(() => ({ defauts: [] })),
    ])
    racine.render(
      <StrictMode>
        <App carte={carte} reglages={reglages} />
      </StrictMode>,
    )
  } catch {
    racine.render(<p role="alert">Application indisponible.</p>)
  }
}
void demarrer()
