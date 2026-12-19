# Extend only the Route-enabled Deployment. Never mount MaaS API keys into the proxy.
.spec.template.spec.containers[0].env += [{name:"LAB_ROUTE_HOST",value:$route}] |
.spec.template.spec.volumes += [
  {name:"oauth-tls",secret:{secretName:"guardrail-lab-tls",defaultMode:288}},
  {name:"oauth-session",secret:{secretName:"guardrail-lab-session",defaultMode:288}}
] |
.spec.template.spec.containers += [{
  name:"oauth-proxy",image:$proxy,
  ports:[{name:"oauth-https",containerPort:8443,protocol:"TCP"}],
  args:[
    "--provider=openshift",
    "--openshift-service-account=guardrail-lab",
    "--scope=user:info user:check-access",
    ("--openshift-sar="+({namespace:"maas-guardrails-ui",resource:"services",resourceName:"guardrail-lab-web",verb:"use"}|tojson)),
    "--http-address=","--https-address=:8443",
    "--upstream=http://127.0.0.1:8080","--upstream-timeout=160s",
    ("--redirect-url=https://"+$route+"/oauth/callback"),
    "--tls-cert=/etc/lab-tls/tls.crt","--tls-key=/etc/lab-tls/tls.key",
    "--cookie-secret-file=/etc/lab-session/secret","--cookie-name=__Host-guardrail-lab",
    "--cookie-secure=true","--cookie-httponly=true","--cookie-expire=15m",
    "--pass-host-header=true","--pass-user-headers=true","--pass-access-token=false",
    "--pass-basic-auth=false","--request-logging=false","--skip-provider-button=true"
  ],
  volumeMounts:[
    {name:"oauth-tls",mountPath:"/etc/lab-tls",readOnly:true},
    {name:"oauth-session",mountPath:"/etc/lab-session",readOnly:true}
  ],
  readinessProbe:{tcpSocket:{port:8443},periodSeconds:5},
  livenessProbe:{tcpSocket:{port:8443},initialDelaySeconds:20,periodSeconds:20},
  resources:{requests:{cpu:"10m",memory:"32Mi"},limits:{cpu:"250m",memory:"128Mi"}},
  securityContext:{readOnlyRootFilesystem:true,allowPrivilegeEscalation:false,capabilities:{drop:["ALL"]}}
}]
