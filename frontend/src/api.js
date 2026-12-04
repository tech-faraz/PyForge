const baseUrl = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')

export async function submitSource(action, source, optimize, signal) {
  const response = await fetch(`${baseUrl}/api/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, optimize }),
    signal,
  })
  if (!response.ok) {
    if (response.status === 413 || response.status === 422) {
      const error = await response.json()
      throw new Error(error.detail || 'The compiler rejected the request.')
    }
    throw new Error('The compiler service could not complete the request.')
  }
  return response.json()
}
