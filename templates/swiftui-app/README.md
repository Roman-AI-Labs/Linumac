# {{APP_NAME}}

SwiftUI iOS app scaffolded by Linumac.

- Bundle ID: `{{BUNDLE_ID}}`
- Deployment target: iOS {{DEPLOYMENT_TARGET}}
- Xcode project source of truth: `project.yml` (XcodeGen)

## Build

```sh
linumac backend add mac --type ssh-mac --host mac.local --user builder --team-id {{TEAM_ID}}
linumac build
```
