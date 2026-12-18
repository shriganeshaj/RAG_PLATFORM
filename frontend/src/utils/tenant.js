/**
 * A tenant id as a person would write it. The API only carries the id (`default`,
 * `acme_corp`, `tenant-b`); there is no display-name field, so this turns the id into a
 * readable label instead of showing a slug.
 */
export function tenantLabel(id) {
  const raw = String(id || '').trim()
  if (!raw || raw === 'default') return 'Default workspace'
  return raw
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .replace(/\b\p{L}/gu, (c) => c.toUpperCase())
}

/** Up to two initials from a display name or email, for avatars. */
export function initialsOf(name) {
  const base = String(name || '').trim()
  if (!base) return '?'
  const local = base.includes('@') ? base.split('@')[0] : base
  const parts = local.split(/[\s._-]+/).filter(Boolean)
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase()
  return local.slice(0, 2).toUpperCase()
}
