import * as monaco from 'monaco-editor/esm/vs/editor/editor.api.js'
import 'monaco-editor/esm/vs/basic-languages/python/python.contribution.js'
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker.js?worker'

globalThis.MonacoEnvironment = { getWorker: () => new EditorWorker() }

monaco.editor.defineTheme('pyforge', {
  base: 'vs-dark',
  inherit: true,
  rules: [
    { token: 'keyword', foreground: 'C7A7FF' },
    { token: 'number', foreground: 'F8C477' },
    { token: 'string', foreground: 'A5D8B3' },
    { token: 'comment', foreground: '8994AD' },
  ],
  colors: {
    'editor.background': '#151B2B',
    'editor.foreground': '#E8EDF8',
    'editorLineNumber.foreground': '#74819B',
    'editorLineNumber.activeForeground': '#C6CFE2',
    'editor.lineHighlightBackground': '#1D2538',
    'editor.selectionBackground': '#403765',
  },
})

export default monaco
