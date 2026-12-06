import type { ConnectionRegistry, RegistryConnection } from './connection-registry'

/** Keep the persisted registry intact while omitting the local route from the UI. */
export function visibleGatewayConnections(connections: RegistryConnection[], enabled: boolean): RegistryConnection[] {
  return enabled ? connections : connections.filter(connection => connection.kind !== 'local')
}

export function rendererConnectionsRegistry<T>(
  registry: ConnectionRegistry,
  localGatewayEnabled: boolean,
  secureTokenStorage: boolean,
  sanitizeConnection: (connection: RegistryConnection) => T
) {
  return {
    version: registry.version,
    primary: registry.primary,
    launchMode: registry.launchMode,
    lastUsed: registry.lastUsed,
    secureTokenStorage,
    connections: visibleGatewayConnections(registry.connections, localGatewayEnabled).map(sanitizeConnection),
    // Send notices only. The raw entries can carry token envelopes (#94246).
    quarantined: (registry.quarantined || []).map(item => {
      const entry = item?.entry
      const label = entry && typeof entry === 'object' && 'label' in entry ? entry.label : ''

      return { reason: String(item?.reason || 'unknown'), label: typeof label === 'string' ? label : '' }
    })
  }
}
