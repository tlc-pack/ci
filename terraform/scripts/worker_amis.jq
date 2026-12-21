# Compare the entire saved plan, including unknowns, except for the two
# provider-computed version fields. Never print the private plan values.
def valid_update($paths):
  .actions == ["update"] and .before != null and .after != null and
  ((.before | delpaths($paths)) == (.after | delpaths($paths))) and
  (all(.after_unknown | paths(. == true); . as $p | $paths | index([$p]) != null));

def check_pair($name; $ami):
  . as $resources |
  ("module.Jenkins-Autoscalers[\"Prod-Autoscaler-Jenkins-" + $name + "\"]") as $module |
  $resources[$module + ".aws_launch_template.autoscaler"] as $lt |
  $resources[$module + ".aws_autoscaling_group.agents"] as $asg |
  ["mixed_instances_policy",0,"launch_template",0,"launch_template_specification",0] as $spec |
  ($spec + ["version"]) as $version |
  if $lt == null and $asg == null then 0
  elif ($lt | valid_update([["image_id"],["latest_version"]])) and
       ($ami | test("^ami-[a-f0-9]{17}$")) and
       $lt.after.image_id == $ami and $lt.before.image_id != $ami and
       $lt.after_unknown.latest_version == true and
       ($asg | valid_update([$version])) and
       ($asg.after_unknown | getpath($version)) == true and
       $lt.before.id != null and
       ($asg.before | getpath($spec)).launch_template_id == $lt.before.id
  then 2
  else error("Unexpected worker change in " + $name) end;

if any((.output_changes // {}) | to_entries[];
       .key != "fleet_guard" and .value.actions != ["no-op"])
then error("Unexpected output change during AMI refresh") else . end |
.variables.fleet_amis.value as $pins |
[.resource_changes[] | select(.mode == "managed" and .change.actions != ["no-op"])] as $updates |
($updates | map({key:.address, value:.change}) | from_entries) as $changes |
{CPU:"cpu", "CPU-SPOT":"cpu", "CPU-Small":"cpu", "CPU-Small-Spot":"cpu",
 GPU:"gpu", "GPU-SPOT":"gpu", "ARM-Graviton3":"arm", "ARM-Graviton3-SPOT":"arm"} |
[to_entries[] | . as $g | $changes | check_pair($g.key; $pins[$g.value])] |
if add == ($updates | length) then true else error("Change outside the pinned worker fleets") end
