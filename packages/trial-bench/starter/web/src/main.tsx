import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Route, Routes } from 'react-router'

function Home() {
  return (
    <main>
      <h1>Clinical follow-up platform</h1>
      <nav aria-label="Applications">
        <ul>
          <li><Link to="/back-office">Back-office</Link></li>
          <li><Link to="/practitioner">Practitioner app</Link></li>
          <li><Link to="/patient">Patient app</Link></li>
        </ul>
      </nav>
    </main>
  )
}

function Section({ title }: { title: string }) {
  return (
    <main>
      <h1>{title}</h1>
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/back-office/*" element={<Section title="Back-office" />} />
        <Route path="/practitioner/*" element={<Section title="Practitioner app" />} />
        <Route path="/patient/*" element={<Section title="Patient app" />} />
      </Routes>
    </BrowserRouter>
  </StrictMode>,
)
