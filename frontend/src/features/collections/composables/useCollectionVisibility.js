import { storeToRefs } from 'pinia'
import { useAuthStore } from '@/stores/auth'

// Display + convenience only: the server decides who may see or change what.
const VISIBILITY_LABELS = { private: 'Private', tenant: 'Shared', restricted: 'Restricted' }

export function useCollectionVisibility() {
  const auth = useAuthStore()
  const { isAdmin } = storeToRefs(auth)

  const isOwner = (c) => Boolean(c.owner_user_id) && c.owner_user_id === auth.user?.user_id
  const canShare = (c) => c.visibility !== 'restricted' && (isOwner(c) || isAdmin.value)
  function visibilityLabel(c) {
    return VISIBILITY_LABELS[c.visibility] || c.visibility
  }
  function visibilityHelp(c) {
    if (c.visibility === 'private') return 'Only the owner and administrators can see this collection.'
    if (c.visibility === 'tenant') return 'Everyone in the workspace can read this collection.'
    return 'Only people it was explicitly shared with can see this collection.'
  }

  return { canShare, visibilityLabel, visibilityHelp }
}
