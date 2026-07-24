import { createContext } from 'react'

/**
 * Handler citation markers / doc links call when clicked:
 *   ({ docId, rev, locator }) => void
 */
export const DocLinkContext = createContext(null)

/**
 * Set of doc IDs already resolved as absent (cited but no file). Populated
 * lazily as the user opens documents — we never pre-fetch every ID in an
 * answer — and used to render those prose links in a muted/dashed style.
 */
export const AbsentIdsContext = createContext(null)
