(.spec.plugins // []) as $list |
if ($list|type)!="array" or (.metadata.resourceVersion|type)!="string" or (.spec|type)!="object"
then error("Invalid console operator response") else . end |
($list|index($name)) as $index |
[{op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion}] as $guard |
if $action=="enable" then
  if $index!=null then []
  elif .spec.plugins==null then $guard+[{op:"add",path:"/spec/plugins",value:[$name]}]
  else $guard+[{op:"add",path:"/spec/plugins/-",value:$name}] end
elif $action=="disable" then
  if $index==null then []
  else ("/spec/plugins/"+($index|tostring)) as $p |
    $guard+[{op:"test",path:$p,value:$name},{op:"remove",path:$p}] end
else error("Unknown operation") end
