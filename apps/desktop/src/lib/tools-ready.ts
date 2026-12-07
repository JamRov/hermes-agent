import type { ToolsReadyInfo } from '@hermes/shared'

import { translateNow } from '@/i18n'
import { announceMcpReload, reloadMcp } from '@/lib/mcp-reload'
import { $gateway } from '@/store/gateway'
import { dismissNotification, notify } from '@/store/notifications'
import { $activeSessionId } from '@/store/session'

type Gateway = Parameters<typeof reloadMcp>[0]

// The set each chat was last told about, for this app run: session.info repeats every turn, and one
// set gets one notice. A chat whose set clears (reloaded, or the tool went away) forgets it, so a set
// that comes back later is announced again.
const shown = new Map<string, string>()

const noticeId = (sessionId: string) => `tools-ready-${sessionId}`

// The notice speaks for "this chat": it leaves when another chat becomes active, and the chat's next
// session.info (on return, or its next turn) shows it again.
$activeSessionId.listen(active => {
  for (const sessionId of [...shown.keys()]) {
    if (sessionId !== active) {
      shown.delete(sessionId)
      dismissNotification(noticeId(sessionId))
    }
  }
})

/** The "New tools ready" notice for a chat whose tools[] holds back tools that became usable, with a
 *  Reload that releases them; or, after an opted-in automatic reload, a note naming what was loaded.
 *  `null` means nothing is held back; `undefined` (field absent) means the event did not say. */
export function showToolsReady(gateway: Gateway, sessionId: string, info: null | ToolsReadyInfo | undefined): void {
  // undefined: a partial session.info (a running flip, a usage tick) that does not report the field.
  if (info === undefined) {
    return
  }

  const tools = [...(info?.tools ?? [])].sort()
  const loaded = info?.auto_loaded ?? []
  const toolsets = (info?.toolsets ?? []).join(', ')

  if (loaded.length > 0) {
    notify({ id: `${noticeId(sessionId)}-loaded`, kind: 'info', message: translateNow('promptNotices.toolsLoaded', toolsets) })
  }

  if (tools.length === 0) {
    if (shown.delete(sessionId)) {
      dismissNotification(noticeId(sessionId))
    }

    return
  }

  const signature = tools.join('\n')

  if (shown.get(sessionId) === signature) {
    return
  }

  shown.set(sessionId, signature)
  notify({
    action: {
      label: translateNow('promptNotices.toolsReadyReload'),
      onClick: () => void reloadMcp(gateway, sessionId).then(outcome => announceMcpReload(outcome))
    },
    id: noticeId(sessionId),
    kind: 'info',
    message: translateNow('promptNotices.toolsReady', toolsets, tools.length),
    persistent: true
  })
}

/** A session.info for the active chat: show or clear its notice when the event reports the field. */
export function offerToolsReadyFromInfo(
  isActiveEvent: boolean,
  sessionId: null | string | undefined,
  payload: undefined | { tools_ready?: null | ToolsReadyInfo }
): void {
  const gateway = $gateway.get()

  if (isActiveEvent && sessionId && gateway && payload && 'tools_ready' in payload) {
    showToolsReady(gateway, sessionId, payload.tools_ready ?? null)
  }
}
