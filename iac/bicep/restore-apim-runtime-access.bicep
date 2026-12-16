@description('System-assigned principal of the restored APIM service.')
param principalId string

param cognitiveAccountNames array = [
  'red-scus-contentsafety'
  'red-scus-apim-trsl'
]

param mapsResourceGroupName string = 'red-azuremaps-rg'
param mapsAccountName string = 'red-tothemap-am'

resource accounts 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = [for name in cognitiveAccountNames: {
  name: name
}]

resource cognitiveUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (name, i) in cognitiveAccountNames: {
  name: guid(accounts[i].id, principalId, 'recovery-cognitive-user')
  scope: accounts[i]
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'a97b65f3-24c7-4388-baec-2e87135dc908')
  }
}]

module mapsAccess './modules/restore-apim-maps-access.bicep' = {
  name: 'restoreApimMapsAccess'
  scope: resourceGroup(mapsResourceGroupName)
  params: {
    principalId: principalId
    mapsAccountName: mapsAccountName
  }
}
