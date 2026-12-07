// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { $gateway } from '@/store/gateway'
import { $activeSessionId } from '@/store/session'

import { offerToolsReadyFromInfo, showToolsReady } from './tools-ready'

const mocks = vi.hoisted(() => ({
  announceMcpReload: vi.fn(),
  dismissNotification: vi.fn(),
  notify: vi.fn(),
  reloadMcp: vi.fn()
}))

vi.mock('@/store/notifications', () => ({ dismissNotification: mocks.dismissNotification, notify: mocks.notify }))
vi.mock('@/lib/mcp-reload', () => ({ announceMcpReload: mocks.announceMcpReload, reloadMcp: mocks.reloadMcp }))

const gateway = { request: vi.fn() }
const ha = { auto_loaded: [], tools: ['ha_get_state', 'ha_list_entities'], toolsets: ['homeassistant'] }

// Each test uses its own session id: the shown-set memory lives for the app run, as in the app.
describe('the New tools ready notice', () => {
  beforeEach(() => {
    Object.values(mocks).forEach(mock => mock.mockReset())
    mocks.reloadMcp.mockResolvedValue({ deferred: false, sessionServers: null, unavailable: [] })
  })

  it('shows one notice with Reload for a new set', () => {
    showToolsReady(gateway, 'a1', ha)

    expect(mocks.notify).toHaveBeenCalledTimes(1)
    expect(mocks.notify).toHaveBeenCalledWith(
      expect.objectContaining({
        action: expect.objectContaining({ label: 'Reload' }),
        id: 'tools-ready-a1',
        message: 'New tools are ready for this chat: homeassistant (2 tools)'
      })
    )
  })

  it('same set twice shows once', () => {
    showToolsReady(gateway, 'a2', ha)
    showToolsReady(gateway, 'a2', { ...ha, tools: [...ha.tools].reverse() })

    expect(mocks.notify).toHaveBeenCalledTimes(1)
  })

  it('shows again once the set cleared and came back', () => {
    showToolsReady(gateway, 'a3', ha)
    showToolsReady(gateway, 'a3', null)
    showToolsReady(gateway, 'a3', ha)

    expect(mocks.notify).toHaveBeenCalledTimes(2)
    expect(mocks.dismissNotification).toHaveBeenCalledWith('tools-ready-a3')
  })

  it('a session.info without the field changes nothing', () => {
    showToolsReady(gateway, 'a5', ha)
    showToolsReady(gateway, 'a5', undefined)
    showToolsReady(gateway, 'a5', ha)

    expect(mocks.notify).toHaveBeenCalledTimes(1)
    expect(mocks.dismissNotification).not.toHaveBeenCalled()
  })

  it('Reload calls reload.mcp for that session', async () => {
    showToolsReady(gateway, 's1', ha)
    mocks.notify.mock.calls[0][0].action.onClick()
    await vi.waitFor(() => expect(mocks.announceMcpReload).toHaveBeenCalled())

    expect(mocks.reloadMcp).toHaveBeenCalledWith(gateway, 's1')
  })

  it('auto_loaded shows Loaded new tools without an action', () => {
    showToolsReady(gateway, 'a4', { auto_loaded: ['ha_get_state'], tools: [], toolsets: ['homeassistant'] })

    expect(mocks.notify).toHaveBeenCalledTimes(1)
    const input = mocks.notify.mock.calls[0][0]
    expect(input.message).toBe('Loaded new tools: homeassistant')
    expect(input.action).toBeUndefined()
  })

  it('leaves with its chat and comes back with it', () => {
    $activeSessionId.set('b1')
    showToolsReady(gateway, 'b1', ha)
    $activeSessionId.set('b2')

    expect(mocks.dismissNotification).toHaveBeenCalledWith('tools-ready-b1')

    $activeSessionId.set('b1')
    showToolsReady(gateway, 'b1', ha)

    expect(mocks.notify).toHaveBeenCalledTimes(2)
  })

  it('a session.info offers only for the active chat and only when it reports the field', () => {
    $gateway.set(gateway as never)
    $activeSessionId.set('c1')
    offerToolsReadyFromInfo(false, 'c1', { tools_ready: ha })
    offerToolsReadyFromInfo(true, 'c1', {})
    expect(mocks.notify).not.toHaveBeenCalled()

    offerToolsReadyFromInfo(true, 'c1', { tools_ready: ha })
    expect(mocks.notify).toHaveBeenCalledTimes(1)
  })
})
