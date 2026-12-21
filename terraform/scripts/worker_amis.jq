# Compare the entire saved plan, including unknowns, except for the two
# provider-computed version fields. Never print the private plan values.
def valid_update($paths):
  .actions == ["update"] and .before != null and .after != null and
  ((.before | delpaths($paths)) == (.after | delpaths($paths))) and
  (all(.after_unknown | paths(. == true); . as $p | $paths | index([$p]) != null));

def check_pair($name; $ami):
  . as $resources |
  ("Prod-Autoscaler-Jenkins-" + $name) as $group |
  ("module.Jenkins-Autoscalers[\"" + $group + "\"]") as $module |
  $resources[$module + ".aws_launch_template.autoscaler"] as $lt |
  $resources[$module + ".aws_autoscaling_group.agents"] as $asg |
  ["mixed_instances_policy",0,"launch_template",0,"launch_template_specification",0] as $spec |
  ($spec + ["version"]) as $version |
  ($asg.before | getpath($spec)) as $old |
  if ([$lt,$asg] | all(. == null or .actions == ["no-op"])) then {count:0}
  elif ($asg | valid_update([$version])) and
       ($ami | test("^ami-[a-f0-9]{17}$")) and $lt.after.image_id == $ami and
       $lt.before.id != null and $old.launch_template_id == $lt.before.id then
    if ($lt | valid_update([["image_id"],["latest_version"]])) and
       $lt.before.image_id != $ami and $lt.after_unknown.latest_version == true and
       ($asg.after_unknown | getpath($version)) == true
    then {count:2}
    # Terraform may have created the new version just before an interruption.
    # Require an explicit adjacent pin and verify both versions in EC2.
    elif $lt.actions == ["no-op"] and $lt.before == $lt.after and
         ($old.version | test("^[1-9][0-9]*$")) and
         ($old.version | tonumber) + 1 == $lt.before.latest_version and
         ($asg.after | getpath($version)) == ($lt.before.latest_version | tostring) and
         ($asg.after_unknown | getpath($version)) != true
    then {count:1, split:{group:$group, template:$lt.before.id, version:$lt.before.latest_version, ami:$ami}}
    else error("Unexpected worker version in " + $name) end
  else error("Unexpected worker change in " + $name) end;

if any((.output_changes // {}) | to_entries[];
       .key != "fleet_guard" and .value.actions != ["no-op"])
then error("Unexpected output change during AMI refresh") else . end |
.variables.fleet_amis.value as $pins |
[.resource_changes[] | select(.mode == "managed")] as $managed |
($managed | map({key:.address, value:.change}) | from_entries) as $changes |
{CPU:"cpu", "CPU-SPOT":"cpu", "CPU-Small":"cpu", "CPU-Small-Spot":"cpu",
 GPU:"gpu", "GPU-SPOT":"gpu", "ARM-Graviton3":"arm", "ARM-Graviton3-SPOT":"arm"} |
[to_entries[] | . as $g | $changes | check_pair($g.key; $pins[$g.value])] |
if (map(.count) | add) == ([$managed[] | select(.change.actions != ["no-op"])] | length)
then [.[] | select(.count == 1) | .split] else error("Change outside the pinned worker fleets") end
