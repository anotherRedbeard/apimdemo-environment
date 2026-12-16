@description('Name of the missing API Management service.')
param apimName string

param location string = resourceGroup().location
param orgName string
param adminEmail string
param clientId string
param tenantName string
param authServerEndpointUrl string

@secure()
param clientSecret string

@description('Existing identity referenced by saved API policies.')
param existingIdentityName string = 'uami-scus-apim'

param keyVaultName string
param eventHubNamespaceName string
param openAiAccountNames array
param appInsightsName string
param githubRepository string = 'anotherRedbeard/apimdemo-environment'

resource existingIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = {
  name: existingIdentityName
}

// Recreate only APIM; surviving backends, vaults, and monitoring resources are not redeployed.
resource service 'Microsoft.ApiManagement/service@2024-05-01' = {
  name: apimName
  location: location
  sku: {
    name: 'Developer'
    capacity: 1
  }
  identity: {
    type: 'SystemAssigned, UserAssigned'
    userAssignedIdentities: {
      '${existingIdentity.id}': {}
    }
  }
  properties: {
    publisherName: orgName
    publisherEmail: adminEmail
    virtualNetworkType: 'None'
    developerPortalStatus: 'Enabled'
  }
}

resource portalIdentity 'Microsoft.ApiManagement/service/identityProviders@2024-05-01' = {
  parent: service
  name: 'aad'
  properties: {
    type: 'aad'
    clientId: clientId
    clientSecret: clientSecret
    clientLibrary: 'MSAL-2'
    authority: split(environment().authentication.loginEndpoint, '/')[2]
    signinTenant: tenantName
    allowedTenants: [
      tenantName
    ]
  }
}

resource authorizationServer 'Microsoft.ApiManagement/service/authorizationServers@2024-05-01' = {
  parent: service
  name: 'aad-oauth'
  properties: {
    displayName: 'AAD-OAuth'
    authorizationEndpoint: '${authServerEndpointUrl}/oauth2/v2.0/authorize'
    authorizationMethods: [
      'GET'
      'POST'
    ]
    clientAuthenticationMethod: [
      'Body'
    ]
    bearerTokenSendingMethods: [
      'authorizationHeader'
    ]
    clientId: clientId
    clientSecret: clientSecret
    clientRegistrationEndpoint: 'https://localhost'
    defaultScope: 'User.Read'
    grantTypes: [
      'authorizationCode'
    ]
    tokenEndpoint: '${authServerEndpointUrl}/oauth2/v2.0/token'
  }
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

resource vaultReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, service.id, 'recovery-secrets-user')
  scope: vault
  properties: {
    principalId: service.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
}

resource eventHubNamespace 'Microsoft.EventHub/namespaces@2024-01-01' existing = {
  name: eventHubNamespaceName
}

resource eventHubSender 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(eventHubNamespace.id, service.id, 'recovery-event-sender')
  scope: eventHubNamespace
  properties: {
    principalId: service.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '2b629674-e913-4c01-ae53-ef4638d8f975')
  }
}

resource openAiAccounts 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = [for name in openAiAccountNames: {
  name: name
}]

resource openAiUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (name, i) in openAiAccountNames: {
  name: guid(openAiAccounts[i].id, service.id, 'recovery-openai-user')
  scope: openAiAccounts[i]
  properties: {
    principalId: service.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')
  }
}]

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource metricsPublisher 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appInsights.id, service.id, 'recovery-metrics-publisher')
  scope: appInsights
  properties: {
    principalId: service.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '3913510d-42f4-4e42-8a64-420c390055eb')
  }
}

module runtimeAccess './restore-apim-runtime-access.bicep' = {
  name: 'restoreApimRuntimeAccess'
  params: {
    principalId: service.identity.principalId
  }
}

// This identity is separate from APIM's runtime identity and cannot administer other services.
resource recoveryIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: '${apimName}-recovery'
  location: location
}

resource githubFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2024-11-30' = {
  parent: recoveryIdentity
  name: 'github-dev'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: 'repo:${githubRepository}:environment:dev'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}

resource recoveryPublisher 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(service.id, recoveryIdentity.id, 'recovery-publisher')
  scope: service
  properties: {
    principalId: recoveryIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '312a565d-c81f-4fd8-895a-4e21e48d571c')
  }
}

output gatewayUrl string = service.properties.gatewayUrl
output developerPortalUrl string = service.properties.developerPortalUrl
output principalId string = service.identity.principalId
output recoveryClientId string = recoveryIdentity.properties.clientId
