# KALLAH hosting gateway

Hosting_v01 owns the root dispatcher, setup and verification. The three gitlinks point to reviewed environment source commits. Develop backend features on Dev_v01 and promote reviewed changes to Test_v01 and prd_v01. Publish is the preserved legacy branch. Never deploy a live change, run SQL, rotate keys or upgrade live device data as part of a source-only task.

Read .ai/docs/deployment/Hosting.md before changing routing. Preserve one cPanel application, one root virtualenv, one private .env, independent worker processes for scoped code, existing device sessions, branch-scoped authentication and isolated DB/R2 settings. Do not import multiple scoped apps into the same interpreter or create nested Passenger mounts. Update .ai/project.md with changes, actual verification and pending hosting acceptance.
