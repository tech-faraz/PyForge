import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import App from '../App.jsx'
import { programs } from '../examples/programs.js'

vi.mock('../components/SourceEditor.jsx', () => ({
  default: ({ source, onChange, focusSpan }) => (
    <textarea aria-label="Python source editor" value={source}
      data-focus={focusSpan?.start.line + ':' + focusSpan?.start.column}
      onChange={event => onChange(event.target.value)} />
  ),
}))

const position = { start: { line: 2, column: 7 }, end: { line: 2, column: 12 } }
const stats = {
  enabled: true, constants_folded: 2, operands_propagated: 5, branches_simplified: 0,
  dead_instructions_removed: 5, unreachable_blocks_removed: 0,
}

function compiled({ enabled = true, overrides = {} } = {}) {
  return {
    status: 'succeeded', optimization_enabled: enabled,
    completed_phases: ['lexer', 'parser', 'semantic', 'ir', ...(enabled ? ['optimizer'] : []), 'codegen'],
    diagnostics: [],
    artifacts: {
      tokens: [{ kind: 'INTEGER', lexeme: '7', span: position }],
      ast: { root_id: 0, nodes: [
        { id: 0, kind: 'Module', span: position, fields: { items: [{ node_id: 1 }] } },
        { id: 1, kind: 'FunctionDef', span: position, fields: { name: 'factorial', body: { node_id: 2 } } },
        { id: 2, kind: 'Block', span: position, fields: {} },
      ] },
      symbols: {
        module_scope: { id: 0, name: '<module>', symbols: [{ id: 5, name: 'factorial', kind: 'function', arity: { minimum: 1, maximum: 1 }, declaration_span: position }] },
        function_scopes: [{ id: 1, name: 'factorial', symbols: [{ id: 6, name: 'n', kind: 'parameter' }] }],
      },
      ir: { text: 't0 = add t1, t2' },
      optimized_ir: { text: enabled ? 't0 = const 7' : 't0 = add t1, t2', optimization: { ...stats, enabled } },
      bytecode: { text: '0000  PUSH_CONST' },
    },
    ...overrides,
  }
}

function ok(body) {
  return { ok: true, json: async () => body }
}

function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

function action(label) {
  fireEvent.click(screen.getByRole('button', { name: label }))
}

function tab(label) {
  fireEvent.click(screen.getByRole('tab', { name: label }))
}

function posted(index = 0) {
  return JSON.parse(fetch.mock.calls[index][1].body)
}

beforeEach(() => vi.stubGlobal('fetch', vi.fn()))
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals() })

test('runs current source with optimization and displays exact console output and phases', async () => {
  fetch.mockResolvedValue(ok({
    compilation: compiled(),
    execution: { status: 'completed', stdout: '6\n24\n120\n', diagnostics: [], instructions_executed: 145 },
  }))
  render(<App />)
  action('Run')
  expect(fetch.mock.calls[0][0]).toBe('/api/run')
  expect(posted()).toEqual({ source: programs.factorial.source, optimize: true })
  await screen.findByText('Execution completed')
  expect(screen.getByLabelText('Program output').textContent).toBe('6\n24\n120\n')
  expect(screen.getByText('145 IR operations')).toBeTruthy()
  expect(screen.getAllByText('Complete')).toHaveLength(6)
})

test('compiles without running and shows all artifact views with an IR comparison', async () => {
  fetch.mockResolvedValue(ok(compiled()))
  render(<App />)
  action('Compile')
  expect(fetch.mock.calls[0][0]).toBe('/api/compile')
  await screen.findByText('Compilation succeeded')
  expect(screen.getByText('INTEGER')).toBeTruthy()
  expect(screen.getByLabelText('Program output').textContent).toContain('Run a program')
  tab('AST')
  fireEvent.click(screen.getByRole('button', { name: /FunctionDef factorial/ }))
  expect(screen.getByText('Block')).toBeTruthy()
  tab('Symbols')
  fireEvent.change(screen.getByRole('combobox', { name: 'Scope' }), { target: { value: '1' } })
  expect(screen.getByText('parameter')).toBeTruthy()
  tab('Original IR')
  expect(screen.getByText('t0 = add t1, t2')).toBeTruthy()
  tab('Optimized IR')
  action('Compare IR')
  expect(screen.getByText('t0 = add t1, t2')).toBeTruthy()
  expect(screen.getByText('t0 = const 7')).toBeTruthy()
  tab('Bytecode')
  expect(screen.getByText('0000 PUSH_CONST')).toBeTruthy()
})

test('toggling optimization invalidates a result and submits the disabled option', async () => {
  fetch.mockResolvedValue(ok(compiled({ enabled: false })))
  render(<App />)
  fireEvent.click(screen.getByRole('switch', { name: 'Optimize' }))
  action('Compile')
  await screen.findByText('Compilation succeeded')
  expect(posted().optimize).toBe(false)
  expect(screen.getByText('Skipped')).toBeTruthy()
  tab('Optimized IR')
  expect(screen.getByText('Optimization skipped')).toBeTruthy()
})

test('editor edits cancel an in-flight request and ignore its response', async () => {
  const old = deferred()
  fetch.mockReturnValueOnce(old.promise)
  render(<App />)
  action('Run')
  expect(screen.getByRole('status').textContent).toBe('Running…')
  fireEvent.change(screen.getByLabelText('Python source editor'), { target: { value: 'print(99)' } })
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
  await act(async () => old.resolve(ok({
    compilation: compiled(), execution: { status: 'completed', stdout: 'obsolete\n', diagnostics: [] },
  })))
  expect(screen.getByRole('status').textContent).toBe('Ready')
  expect(screen.queryByText('obsolete')).toBeNull()
})

test('an older response cannot overwrite artifacts or output from a newer submission', async () => {
  const old = deferred()
  fetch.mockReturnValueOnce(old.promise).mockResolvedValueOnce(ok({
    compilation: compiled(),
    execution: { status: 'completed', stdout: 'new\n', diagnostics: [], instructions_executed: 3 },
  }))
  render(<App />)
  action('Compile')
  fireEvent.change(screen.getByLabelText('Python source editor'), { target: { value: 'print("new")' } })
  action('Run')
  await screen.findByText('Execution completed')
  expect(posted(1).source).toBe('print("new")')
  await act(async () => old.resolve(ok(compiled({ overrides: { status: 'failed', completed_phases: [] } }))))
  expect(screen.getByRole('status').textContent).toBe('Execution completed')
  expect(screen.getByLabelText('Program output').textContent).toBe('new\n')
})

test('loads examples and reset restores the selected example while clearing output', async () => {
  fetch.mockResolvedValue(ok({
    compilation: compiled(),
    execution: { status: 'completed', stdout: '[3, 9, 5]\n', diagnostics: [], instructions_executed: 10 },
  }))
  render(<App />)
  const editor = screen.getByLabelText('Python source editor')
  fireEvent.change(screen.getByRole('combobox', { name: 'Load example' }), { target: { value: 'lists' } })
  expect(editor.value).toBe(programs.lists.source)
  action('Run')
  await screen.findByText('Execution completed')
  expect(posted().source).toBe(programs.lists.source)
  fireEvent.change(editor, { target: { value: 'x = 1' } })
  action('Reset')
  expect(editor.value).toBe(programs.lists.source)
  expect(screen.queryByText('[3, 9, 5]')).toBeNull()
})

test('shows runtime diagnostics with source navigation and keeps prior output', async () => {
  fetch.mockResolvedValue(ok({
    compilation: compiled(),
    execution: {
      status: 'failed', stdout: 'Before the error\n', instructions_executed: 7,
      diagnostics: [{ phase: 'runtime', severity: 'error', code: 'RUN_DIVISION_BY_ZERO', message: 'Division by zero.', span: position }],
    },
  }))
  render(<App />)
  action('Run')
  await screen.findByText('Runtime error')
  expect(screen.getByLabelText('Program output').textContent).toBe('Before the error\n')
  expect(screen.getByText('RUN_DIVISION_BY_ZERO')).toBeTruthy()
  action('Line 2, col 7')
  expect(screen.getByLabelText('Python source editor').dataset.focus).toBe('2:7')
})

test('keeps earlier artifacts and distinguishes a compiler failure', async () => {
  fetch.mockResolvedValue(ok(compiled({
    overrides: {
      status: 'failed', completed_phases: ['lexer'],
      diagnostics: [{ phase: 'parser', severity: 'error', code: 'SYN_EXPECTED_TOKEN', message: 'Expected a token.', span: position }],
      artifacts: { tokens: [{ kind: 'INTEGER', lexeme: '1', span: position }] },
    },
  })))
  render(<App />)
  action('Compile')
  await screen.findByText('Compilation failed')
  expect(screen.getByText('SYN_EXPECTED_TOKEN')).toBeTruthy()
  expect(screen.getByText('INTEGER')).toBeTruthy()
  tab('AST')
  expect(screen.getByText('Artifact unavailable')).toBeTruthy()
})

test('reports an unreachable service and allows a successful retry', async () => {
  fetch.mockRejectedValueOnce(new TypeError('network')).mockResolvedValueOnce(ok(compiled()))
  render(<App />)
  action('Compile')
  expect((await screen.findByRole('alert')).textContent).toContain('Could not reach the compiler')
  action('Compile')
  await waitFor(() => expect(screen.getByRole('status').textContent).toBe('Compilation succeeded'))
  expect(screen.queryByRole('alert')).toBeNull()
})

test('converts code-point columns to Monaco UTF-16 columns', async () => {
  const { monacoPosition } = await vi.importActual('../components/SourceEditor.jsx')
  const model = { getLineCount: () => 1, getLineContent: () => 'a😺b' }
  expect(monacoPosition(model, { line: 1, column: 3 })).toEqual({ lineNumber: 1, column: 4 })
})

test('handles a provider startup page without treating it as compiler data', async () => {
  fetch.mockResolvedValueOnce({ ok: true, status: 200, json: async () => { throw new SyntaxError() } })
  render(<App />)
  action('Run')
  expect((await screen.findByRole('alert')).textContent).toContain('If the service is starting up')
})

test('shows the server retry delay when public requests are rate limited', async () => {
  fetch.mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Request limit reached.' }), {
    status: 429, headers: { 'Retry-After': '12' },
  }))
  render(<App />)
  action('Compile')
  expect((await screen.findByRole('alert')).textContent).toBe('Request limit reached. Wait 12 seconds before retrying.')
})

test('shows a startup hint and stops waiting for an unresponsive service', async () => {
  vi.useFakeTimers()
  fetch.mockImplementationOnce((_url, { signal }) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
  }))
  render(<App />)
  action('Run')
  act(() => vi.advanceTimersByTime(5_000))
  expect(screen.getByRole('status').textContent).toBe('Waiting for compiler service…')
  await act(async () => vi.advanceTimersByTime(115_000))
  expect(screen.getByRole('alert').textContent).toContain('did not respond within two minutes')
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
})
