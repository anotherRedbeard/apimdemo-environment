param principalId string
param mapsAccountName string

resource maps 'Microsoft.Maps/accounts@2023-06-01' existing = {
  name: mapsAccountName
}

resource mapsReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(maps.id, principalId, 'recovery-maps-reader')
  scope: maps
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '423170ca-a8f6-4b0f-8487-9e4eb8f49bfa')
  }
}
