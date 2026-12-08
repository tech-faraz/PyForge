import { useEffect, useRef, useState } from 'react'
import { AlertCircle, Check, ChevronDown, Circle, Code2, FileCode2, Play, RotateCcw, Terminal, Zap } from 'lucide-react'
import { submitSource } from './api.js'
import Inspector from './components/Inspector.jsx'
import SourceEditor from './components/SourceEditor.jsx'
import { programs } from './examples/programs.js'

const phases = [
  ['lexer', 'Lexer'], ['parser', 'Parser'], ['semantic', 'Semantic'],
  ['ir', 'IR generation'], ['optimizer', 'Optimizer'], ['codegen', 'Bytecode'],
]
const noDiagnostics = []
const STARTUP_HINT_MS = 5_000
const REQUEST_TIMEOUT_MS = 120_000

function PhaseOverview({ compilation }) {
  const done = compilation?.completed_phases ?? []
  const failed = compilation?.diagnostics.find(item => item.severity === 'error')?.phase
  return (
    <section className="pipeline" aria-label="Compiler phases">
      {phases.map(([key, label]) => {
        const state = done.includes(key) ? 'Complete'
          : failed === key ? 'Failed'
            : key === 'optimizer' && !compilation?.optimization_enabled && compilation?.artifacts.optimized_ir ? 'Skipped' : 'Pending'
        return <div className="phase" key={key} data-state={state}>
          <span className="phase-icon">{state === 'Complete' ? <Check size={15} /> : state === 'Failed' ? <AlertCircle size={15} /> : <Circle size={12} />}</span>
          <span><strong>{label}</strong><small>{state}</small></span>
        </div>
      })}
    </section>
  )
}

function Diagnostics({ items, onFocus }) {
  if (!items.length) return null
  return (
    <section className="diagnostics" aria-label="Diagnostics">
      <h3><AlertCircle size={17} /> Diagnostics</h3>
      <ul>{items.map((item, index) => (
        <li key={index}>
          <div>
            <span className="diagnostic-code">{item.code}</span>
            <span className="diagnostic-phase">{item.phase}</span>
            {item.span && <button className="location-button" type="button" onClick={() => onFocus({ ...item.span })}>Line {item.span.start.line}, col {item.span.start.column}</button>}
          </div>
          <p>{item.message}</p>
        </li>
      ))}</ul>
    </section>
  )
}

export default function App() {
  const [example, setExample] = useState('factorial')
  const [source, setSource] = useState(programs.factorial.source)
  const [optimize, setOptimize] = useState(true)
  const [tab, setTab] = useState('tokens')
  const [response, setResponse] = useState(null)
  const [pending, setPending] = useState(null)
  const [slowRequest, setSlowRequest] = useState(false)
  const [transportError, setTransportError] = useState('')
  const [focusSpan, setFocusSpan] = useState(null)
  const request = useRef(null)

  useEffect(() => () => {
    request.current?.abort()
    request.current = null
  }, [])

  const compilation = response?.compilation
  const execution = response?.execution
  const diagnostics = response ? [...compilation.diagnostics, ...(execution?.diagnostics ?? [])] : noDiagnostics
  const failed = compilation?.status === 'failed' || execution?.status === 'failed'
  const status = pending ? (slowRequest ? 'Waiting for compiler service…' : pending === 'run' ? 'Running…' : 'Compiling…')
    : transportError ? 'Request failed'
      : failed ? (execution?.status === 'failed' ? 'Runtime error' : 'Compilation failed')
        : execution ? 'Execution completed' : compilation ? 'Compilation succeeded' : 'Ready'

  function clearResult() {
    request.current?.abort()
    request.current = null
    setPending(null)
    setSlowRequest(false)
    setResponse(null)
    setTransportError('')
    setFocusSpan(null)
  }

  function edit(value) {
    clearResult()
    setSource(value)
  }

  async function submit(action) {
    clearResult()
    const controller = new AbortController()
    request.current = controller
    setPending(action)
    const startupHint = setTimeout(() => {
      if (request.current === controller) setSlowRequest(true)
    }, STARTUP_HINT_MS)
    const deadline = setTimeout(() => {
      if (request.current !== controller) return
      clearResult()
      setTransportError('The compiler did not respond within two minutes. Try again after the service starts.')
    }, REQUEST_TIMEOUT_MS)
    try {
      const result = await submitSource(action, source, optimize, controller.signal)
      if (request.current === controller) {
        setResponse(action === 'run' ? result : { compilation: result, execution: null })
      }
    } catch (error) {
      if (request.current === controller && !controller.signal.aborted) {
        setTransportError(error instanceof TypeError ? 'Could not reach the compiler. Check your connection or wait for the service to start, then retry.' : error.message)
      }
    } finally {
      clearTimeout(startupHint)
      clearTimeout(deadline)
      if (request.current === controller) {
        request.current = null
        setPending(null)
      }
    }
  }

  return (
    <div className="app">
      <header className="topbar">
        <div className="shell brand-row">
          <div className="brand"><span className="brand-mark"><Code2 size={23} strokeWidth={2.4} /></span><strong>PyForge</strong></div>
          <span className="brand-caption">Python subset compiler</span>
        </div>
      </header>
      <main className="shell workspace">
        <div className="workspace-heading">
          <div><h1>Compiler workbench</h1><p>Write, compile, and run code. Inspect every phase.</p></div>
          <span className="run-status" role="status" data-state={failed || transportError ? 'error' : compilation && !pending ? 'success' : pending ? 'busy' : 'idle'}>
            {pending ? <span className="spinner" /> : failed || transportError ? <AlertCircle size={16} /> : compilation ? <Check size={17} /> : <Circle size={13} />}{status}
          </span>
        </div>
        <PhaseOverview compilation={compilation} />
        <div className="workbench">
          <div className="source-column">
            <section className="panel editor-panel" aria-labelledby="editor-title">
              <div className="panel-heading"><FileCode2 size={19} /><h2 id="editor-title">Source editor</h2><span className="panel-meta">main.py</span></div>
              <div className="editor-toolbar">
                <label className="example-select">
                  <span className="sr-only">Load example</span>
                  <select value={example} onChange={event => { const next = event.target.value; setExample(next); edit(programs[next].source) }}>
                    {Object.entries(programs).map(([key, value]) => <option key={key} value={key}>{value.label}</option>)}
                  </select>
                  <ChevronDown size={16} aria-hidden="true" />
                </label>
                <button className="button subtle reset-button" type="button" onClick={() => edit(programs[example].source)}><RotateCcw size={16} /> Reset</button>
                <label className="optimize-toggle">
                  <input type="checkbox" role="switch" checked={optimize} onChange={event => { clearResult(); setOptimize(event.target.checked) }} />
                  <span className="switch-track" aria-hidden="true" />
                  Optimize
                </label>
              </div>
              <SourceEditor source={source} onChange={edit} diagnostics={diagnostics} focusSpan={focusSpan} />
              <div className="editor-actions">
                <span className="editor-language">Python subset</span>
                <button className="button secondary" type="button" onClick={() => submit('compile')}><Zap size={16} /> Compile</button>
                <button className="button primary" type="button" onClick={() => submit('run')}><Play size={16} fill="currentColor" /> Run</button>
              </div>
            </section>
            <section className="panel output-panel" aria-labelledby="output-title">
              <div className="panel-heading">
                <Terminal size={19} /><h2 id="output-title">Output console</h2>
                {execution && <span className="panel-meta" title="Original IR operations charged by the PFVM">{execution.instructions_executed} IR operations</span>}
              </div>
              <pre className="console" aria-label="Program output" tabIndex={0}>{execution?.stdout || (pending === 'run' ? 'Waiting for program output…' : execution ? 'Program produced no output.' : 'Run a program to see its output.')}</pre>
              {transportError && <p className="transport-error" role="alert">{transportError}</p>}
              <Diagnostics items={diagnostics} onFocus={setFocusSpan} />
            </section>
          </div>
          <Inspector tab={tab} onSelect={setTab} compilation={compilation} pending={pending} />
        </div>
      </main>
    </div>
  )
}
