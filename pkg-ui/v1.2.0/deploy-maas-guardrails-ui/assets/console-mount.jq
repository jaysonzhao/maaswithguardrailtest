# Serve a snapshot of the SDK bundle and the user-authorized API over a
# dedicated service port. No bearer tokens enter the static files.
.spec.template.metadata.annotations["lab.openshift.ai/plugin-version"]=$rv |
.spec.template.spec.containers[0].env += [{name:"CONSOLE_PLUGIN",value:"true"}] |
.spec.template.spec.containers[0].ports += [{name:"plugin-https",containerPort:9443}] |
.spec.template.spec.containers[0].volumeMounts += [
  {name:"console-dist",mountPath:"/opt/console-plugin",readOnly:true},
  {name:"console-tls",mountPath:"/var/run/lab-tls",readOnly:true}
] |
.spec.template.spec.volumes += [
  {name:"console-dist",configMap:{name:"guardrail-lab-plugin-dist"}},
  {name:"console-tls",secret:{secretName:"guardrail-lab-console-tls",defaultMode:288}}
]
