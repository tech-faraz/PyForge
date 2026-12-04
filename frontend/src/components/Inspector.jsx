import { useMemo, useState } from 'react'
import { ChevronDown, ChevronLeft, ChevronRight, CodeXml, Columns2, ScanLine } from 'lucide-react'

const tabs = [
  ['tokens', 'Tokens'], ['ast', 'AST'], ['symbols', 'Symbols'],
  ['ir', 'Original IR'], ['optimized_ir', 'Optimized IR'], ['bytecode', 'Bytecode'],
]
const pageSize = 100

function Tokens({ tokens }) {
  const [page, setPage] = useState(0)
  const start = page * pageSize
  return (
    <>
      <div className="artifact-bar">
        <span>{tokens.length} tokens</span>
        <div className="pagination">
          <button className="icon-button" type="button" aria-label="Previous token page" disabled={page === 0} onClick={() => setPage(page - 1)}><ChevronLeft size={16} /></button>
          <span>{start + 1}–{Math.min(start + pageSize, tokens.length)}</span>
          <button className="icon-button" type="button" aria-label="Next token page" disabled={start + pageSize >= tokens.length} onClick={() => setPage(page + 1)}><ChevronRight size={16} /></button>
        </div>
      </div>
      <div className="table-scroll">
        <table>
          <thead><tr><th>Token</th><th>Lexeme</th><th>Position</th></tr></thead>
          <tbody>{tokens.slice(start, start + pageSize).map((token, index) => (
            <tr key={start + index}>
              <td><code className="token-kind">{token.kind}</code></td>
              <td><code className="lexeme">{JSON.stringify(token.lexeme)}</code></td>
              <td className="position">{token.span.start.line}:{token.span.start.column}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </>
  )
}

function astChildren(value, field, children) {
  if (Array.isArray(value)) value.forEach((item, index) => astChildren(item, field + '[' + index + ']', children))
  else if (value && 'node_id' in Object(value)) children.push([field, value.node_id])
}

function AstBranch({ node, nodes, field, root = false }) {
  const [open, setOpen] = useState(root)
  const [limit, setLimit] = useState(pageSize)
  const children = []
  for (const [key, value] of Object.entries(node.fields)) astChildren(value, key, children)
  const { name, identifier, operator, operators, value } = node.fields
  const detail = name ?? identifier ?? operator ?? operators?.join(' ') ?? value?.value
  const label = (
    <>
      {field && <span className="ast-field">{field}</span>}
      <strong>{node.kind}</strong>
      {detail !== undefined && detail !== null && <code>{String(detail)}</code>}
      <span className="ast-location">{node.span.start.line}:{node.span.start.column}</span>
    </>
  )
  return (
    <li>
      {children.length ? (
        <button className="ast-row" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}{label}
        </button>
      ) : <div className="ast-row ast-leaf">{label}</div>}
      {open && children.length > 0 && (
        <ul className="ast-children">
          {children.slice(0, limit).map(([key, id]) => <AstBranch key={key} node={nodes.get(id)} nodes={nodes} field={key} />)}
          {children.length > limit && <li><button className="small-button" type="button" onClick={() => setLimit(limit + pageSize)}>Show more nodes</button></li>}
        </ul>
      )}
    </li>
  )
}

function Ast({ tree }) {
  const nodes = useMemo(() => new Map(tree.nodes.map(node => [node.id, node])), [tree])
  return <><div className="artifact-bar">{tree.nodes.length} nodes</div><ul className="ast-tree"><AstBranch node={nodes.get(tree.root_id)} nodes={nodes} root /></ul></>
}

function displayArity(arity) {
  if (!arity) return '—'
  if (arity.maximum === null) return arity.minimum + '+'
  if (arity.minimum === arity.maximum) return arity.minimum
  return arity.minimum + '–' + arity.maximum
}

function SymbolTables({ symbols }) {
  const [scopeId, setScopeId] = useState(symbols.module_scope.id)
  const [page, setPage] = useState(0)
  const scopes = [symbols.module_scope, ...symbols.function_scopes]
  const scope = scopes.find(item => item.id === scopeId)
  return (
    <>
      <div className="artifact-bar">
        <label className="inline-select">Scope
          <select value={scopeId} onChange={event => { setScopeId(Number(event.target.value)); setPage(0) }}>
            {scopes.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <span>{scope.symbols.length} symbols</span>
      </div>
      <div className="table-scroll">
        <table>
          <thead><tr><th>Name</th><th>Kind</th><th>Arguments</th><th>Declared</th></tr></thead>
          <tbody>{scope.symbols.slice(page * pageSize, (page + 1) * pageSize).map(symbol => (
            <tr key={symbol.id}>
              <td><code className="token-kind">{symbol.name}</code></td>
              <td>{symbol.kind}</td>
              <td>{displayArity(symbol.arity)}</td>
              <td className="position">{symbol.declaration_span ? symbol.declaration_span.start.line + ':' + symbol.declaration_span.start.column : '—'}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      {scope.symbols.length > pageSize && (
        <div className="artifact-bar pagination">
          <button className="small-button" type="button" disabled={!page} onClick={() => setPage(page - 1)}>Previous</button>
          <span>Page {page + 1}</span>
          <button className="small-button" type="button" disabled={(page + 1) * pageSize >= scope.symbols.length} onClick={() => setPage(page + 1)}>Next</button>
        </div>
      )}
    </>
  )
}

function Listing({ title, text }) {
  return <div className="listing">{title && <h3>{title}</h3>}<pre tabIndex={0}>{text}</pre></div>
}

function Optimized({ original, result }) {
  const [compare, setCompare] = useState(false)
  const summary = result.optimization
  return (
    <>
      <div className="artifact-bar">
        <span>{summary.enabled ? 'Optimization enabled' : 'Optimization skipped'}</span>
        <button className="small-button" type="button" aria-pressed={compare} onClick={() => setCompare(!compare)}><Columns2 size={16} /> Compare IR</button>
      </div>
      {summary.enabled && (
        <div className="ir-summary">
          <span><b>{summary.constants_folded}</b> folds</span>
          <span><b>{summary.operands_propagated}</b> propagated</span>
          <span><b>{summary.branches_simplified}</b> branches simplified</span>
          <span><b>{summary.dead_instructions_removed}</b> dead computations removed</span>
          <span><b>{summary.unreachable_blocks_removed}</b> unreachable blocks removed</span>
        </div>
      )}
      {compare ? (
        <div className="ir-comparison">
          <Listing title="Original IR" text={original.text} />
          <Listing title={summary.enabled ? 'Optimized IR' : 'Optimization disabled'} text={result.text} />
        </div>
      ) : <Listing text={result.text} />}
    </>
  )
}

export default function Inspector({ tab, onSelect, compilation, pending }) {
  const artifact = compilation?.artifacts[tab]
  return (
    <section className="panel inspector" aria-labelledby="inspector-title">
      <div className="panel-heading"><CodeXml size={19} /><h2 id="inspector-title">Compiler inspector</h2></div>
      <div className="tabs" role="tablist" aria-label="Compiler artifacts">
        {tabs.map(([key, label], index) => (
          <button
            type="button" role="tab" id={'tab-' + key} key={key} aria-selected={tab === key}
            aria-controls="artifact-panel" tabIndex={tab === key ? 0 : -1} onClick={() => onSelect(key)}
            onKeyDown={event => {
              let next
              if (event.key === 'ArrowRight') next = (index + 1) % tabs.length
              else if (event.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length
              else if (event.key === 'Home') next = 0
              else if (event.key === 'End') next = tabs.length - 1
              else return
              event.preventDefault()
              const value = tabs[next][0]
              onSelect(value)
              document.getElementById('tab-' + value)?.focus()
            }}
          >{label}</button>
        ))}
      </div>
      <div className="inspector-body" id="artifact-panel" role="tabpanel" aria-labelledby={'tab-' + tab}>
        {!artifact ? (
          <div className="empty-inspector">
            <span className="empty-icon"><ScanLine size={29} strokeWidth={1.6} /></span>
            <h3>{pending ? 'Waiting for the compiler' : compilation ? 'Artifact unavailable' : 'No compilation yet'}</h3>
            <p>{pending ? 'Results will appear here.' : compilation ? 'Review the diagnostics for the phase that stopped.' : 'Compile or run your code to inspect what each phase produces.'}</p>
          </div>
        ) : tab === 'tokens' ? <Tokens tokens={artifact} />
          : tab === 'ast' ? <Ast tree={artifact} />
          : tab === 'symbols' ? <SymbolTables symbols={artifact} />
          : tab === 'optimized_ir' ? <Optimized original={compilation.artifacts.ir} result={artifact} />
          : <Listing text={artifact.text} />}
      </div>
    </section>
  )
}
