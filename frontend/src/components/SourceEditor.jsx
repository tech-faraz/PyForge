import { useEffect, useRef, useState } from 'react'

export function monacoPosition(model, position) {
  const lineNumber = Math.min(Math.max(1, position.line), model.getLineCount())
  const line = model.getLineContent(lineNumber)
  const column = Array.from(line).slice(0, Math.max(0, position.column - 1)).join('').length + 1
  return { lineNumber, column }
}

export default function SourceEditor({ source, onChange, diagnostics, focusSpan }) {
  const host = useRef(null)
  const instance = useRef(null)
  const latest = useRef({ source, onChange })
  const [state, setState] = useState('loading')
  latest.current = { source, onChange }

  useEffect(() => {
    let cancelled = false
    let dispose
    import('./monaco.js').then(({ default: monaco }) => {
      if (cancelled) return
      const model = monaco.editor.createModel(latest.current.source, 'python')
      const editor = monaco.editor.create(host.current, {
        model, theme: 'pyforge', automaticLayout: true, minimap: { enabled: false },
        scrollBeyondLastLine: false, fontSize: 14, lineHeight: 24, tabSize: 4,
        insertSpaces: true, detectIndentation: false, padding: { top: 14, bottom: 14 },
        wordWrap: 'on', ariaLabel: 'Python source editor',
      })
      const listener = model.onDidChangeContent(() => {
        const value = model.getValue()
        if (value !== latest.current.source) latest.current.onChange(value)
      })
      instance.current = { monaco, editor, model }
      dispose = () => { listener.dispose(); editor.dispose(); model.dispose() }
      setState('ready')
    }).catch(() => { if (!cancelled) setState('fallback') })
    return () => { cancelled = true; dispose?.(); instance.current = null }
  }, [])

  useEffect(() => {
    const model = instance.current?.model
    if (model && source !== model.getValue()) model.setValue(source)
  }, [source, state])

  useEffect(() => {
    if (!instance.current) return
    const { monaco, model } = instance.current
    monaco.editor.setModelMarkers(model, 'pyforge', diagnostics.filter(item => item.span).map(item => {
      const start = monacoPosition(model, item.span.start)
      const end = monacoPosition(model, item.span.end)
      return {
        startLineNumber: start.lineNumber, startColumn: start.column,
        endLineNumber: end.lineNumber, endColumn: end.column,
        severity: item.severity === 'warning' ? monaco.MarkerSeverity.Warning : monaco.MarkerSeverity.Error,
        message: item.message, code: item.code,
      }
    }))
  }, [diagnostics, state])

  useEffect(() => {
    if (!focusSpan || !instance.current) return
    const { editor, model } = instance.current
    const position = monacoPosition(model, focusSpan.start)
    editor.setPosition(position)
    editor.revealPositionInCenterIfOutsideViewport(position)
    editor.focus()
  }, [focusSpan, state])

  return (
    <div className="editor-area">
      <div ref={host} className="monaco-host" aria-hidden={state !== 'ready'} />
      {state !== 'ready' && (
        <textarea
          className="editor-fallback" spellCheck={false} aria-label="Python source editor"
          value={source} onChange={event => onChange(event.target.value)}
        />
      )}
      {state === 'fallback' && <span className="editor-notice">Monaco unavailable. Editing in plain text.</span>}
    </div>
  )
}
