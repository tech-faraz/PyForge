const baseUrl = (import.meta.env.VITE_API_BASE_URL || '').trim().replace(/\/+$/, '')

export async function submitSource(action, source, optimize, signal) {
  const response = await fetch(`${baseUrl}/api/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, optimize }),
    signal,
  })
  let body
  try {
    body = await response.json()
  } catch (error) {
    if (signal.aborted) throw error
  }

  if ([408, 413, 422, 429, 503].includes(response.status) && typeof body?.detail === 'string') {
    const retryAfter = response.headers?.get('Retry-After')
    const wait = retryAfter && /^\d+$/.test(retryAfter) ? ` Wait ${retryAfter} seconds before retrying.` : ''
    throw new Error(body.detail + wait)
  }
  if ([502, 503, 504].includes(response.status)) {
    throw new Error('The compiler may be starting up. Wait a moment, then try again.')
  }
  if (!response.ok) {
    throw new Error('The compiler service could not complete the request. Try again.')
  }

  const compilation = action === 'run' ? body?.compilation : body
  if (!Array.isArray(compilation?.diagnostics) || !Array.isArray(compilation.completed_phases)
      || !compilation.artifacts || (action === 'run' && !Object.hasOwn(body, 'execution'))) {
    throw new Error('The compiler did not return a program result. If the service is starting up, wait a moment and retry.')
  }
  return body
}
