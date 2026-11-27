import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { App } from './App'
import type { Settings, UiMap } from './map'

async function start(): Promise<void> {
  const root = createRoot(document.getElementById('root') as HTMLElement)
  try {
    const [map, settings] = await Promise.all([
      fetch('/app/ui-map.json').then((r) => r.json() as Promise<UiMap>),
      fetch('/app/config.json')
        .then((r) => r.json() as Promise<Settings>)
        .catch(() => ({ defects: [] })),
    ])
    root.render(
      <StrictMode>
        <App map={map} settings={settings} />
      </StrictMode>,
    )
  } catch {
    root.render(<p role="alert">Application unavailable.</p>)
  }
}
void start()
