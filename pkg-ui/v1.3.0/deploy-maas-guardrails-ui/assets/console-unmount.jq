select(.metadata.uid==$uid and (.metadata.resourceVersion|type)=="string") |
.spec.template.spec as $pod |
($pod.containers|map(.name)|index("ui")) as $idx |
if $idx==null then error("No UI container") else . end |
("/spec/template/spec/containers/"+($idx|tostring)) as $path |
def removals($list;$prefix;$names):
  [($list//[]) | to_entries[] | select(.value.name as $n|$names|index($n)!=null)
    | {op:"remove",path:($prefix+"/"+(.key|tostring))}] | reverse;
(removals($pod.containers[$idx].env;$path+"/env";["CONSOLE_PLUGIN"]) +
 removals($pod.containers[$idx].ports;$path+"/ports";["plugin-https"]) +
 removals($pod.containers[$idx].volumeMounts;$path+"/volumeMounts";["console-dist","console-tls"]) +
 removals($pod.volumes;"/spec/template/spec/volumes";["console-dist","console-tls"]) +
 (if .spec.template.metadata.annotations["lab.openshift.ai/plugin-version"]!=null then
  [{op:"remove",path:"/spec/template/metadata/annotations/lab.openshift.ai~1plugin-version"}] else [] end)) as $del |
 if ($del|length)==0 then [] else [{op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion}]+$del end
