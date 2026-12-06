import { expect, test, vi } from 'vitest'

import { normalizeRegistry } from './connection-registry'
import { rendererConnectionsRegistry, visibleGatewayConnections } from './connection-registry-presentation'
import { assertLocalGatewayAllowed, assertLocalGatewayCommandAllowed } from './local-gateway'
import { runPrimaryBackendStartup } from './primary-backend-startup'
import { readDesktopLaunchConfig } from './renderer-heap-flags'

test('the Desktop local gateway opt-out is scoped and reversible', () => {
  expect(readDesktopLaunchConfig('desktop:\n  local_gateway: false # opt out\n').localGateway).toBe(false)
  expect(readDesktopLaunchConfig('desktop:\n  local_gateway: true\n').localGateway).toBe(true)
  expect(readDesktopLaunchConfig('other:\n  local_gateway: false\n').localGateway).toBeUndefined()
  expect(readDesktopLaunchConfig('').localGateway).toBeUndefined()
  expect(() => assertLocalGatewayAllowed(false)).toThrow(/disabled/)
  expect(() => assertLocalGatewayAllowed(true)).not.toThrow()
  expect(() => assertLocalGatewayCommandAllowed(false, ['gateway', 'ensure'])).toThrow(/disabled/)
  expect(() => assertLocalGatewayCommandAllowed(false, ['config', 'get'])).not.toThrow()
})

test('a remote-only primary reaches its remote without preparing a local runtime', async () => {
  const prepare = vi.fn(() => {
    assertLocalGatewayAllowed(false)

    return 'local'
  })

  const common = {
    assertCurrentAttempt: () => {}, resolveRemote: async () => 'remote',
    connectRemote: async (remote: string) => remote, prepareLocalBackend: prepare,
    ensureLocalRuntime: async (backend: string) => backend,
    waitForDecision: async () => 'continue-local' as const, waitForLocalStart: async () => {}
  }

  await expect(runPrimaryBackendStartup(common)).resolves.toEqual({ kind: 'remote', connection: 'remote' })
  expect(prepare).not.toHaveBeenCalled()
  await expect(runPrimaryBackendStartup({ ...common, connectRemote: async () => { throw new Error('offline') } })).rejects.toThrow('offline')
  expect(prepare).not.toHaveBeenCalled()
  await expect(runPrimaryBackendStartup({ ...common, resolveRemote: async () => null })).rejects.toThrow(/disabled/)
  expect(prepare).toHaveBeenCalledOnce()
})

test('the switcher and fleet keep remote HTTP and SSH entries when the local gateway is disabled', () => {
  const registry = normalizeRegistry({})
  const local = registry.connections[0]
  const http = { ...local, id: 'remote', kind: 'remote' as const }
  const ssh = { ...local, id: 'ssh', kind: 'ssh' as const }
  registry.connections.push(http, ssh)

  expect(visibleGatewayConnections(registry.connections, false)).toEqual([http, ssh])
  expect(visibleGatewayConnections(registry.connections, true)).toBe(registry.connections)
  expect(rendererConnectionsRegistry(registry, false, true, entry => entry.id).connections).toEqual(['remote', 'ssh'])
  expect(registry.connections).toEqual([local, http, ssh])
})
