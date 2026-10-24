# Repository Guidelines

## Project Structure & Module Organization

This workspace currently contains no application source, tests, assets, or build manifests. The hidden `.agents/`, `.codex/`, `.aws/`, and `.git/` directories are reserved metadata locations; do not place application code there.

When introducing the initial implementation, organize application modules, tests, and static assets into clearly named directories, such as `src/`, `tests/`, and `public/`, where appropriate for the chosen framework. Document the resulting layout in the project README.

## Build, Test, and Development Commands

No development, build, lint, or test commands are currently defined. Do not assume that `npm install`, `npm test`, or `npm run build` is supported.

When adding a toolchain, provide reproducible setup instructions and explicit commands for local development, production builds, and verification. Commit the relevant manifest and dependency lockfile, and explain required runtime versions in the README.

## Coding Style & Naming Conventions

No language, formatter, or linter configuration is present. Follow the conventions of the selected language and framework, and keep indentation and naming consistent within each module. Prefer descriptive names that reflect purpose. Introduce formatting and linting configuration alongside the initial implementation so contributors can run the same checks locally.

## Testing Guidelines

No test framework or coverage threshold is configured. Add tests for meaningful behavior and bug fixes as functionality is introduced. Use descriptive test names that identify the behavior and expected outcome, follow the chosen framework's discovery conventions, and document the test command and any required fixtures.

## Commit & Pull Request Guidelines

Git history is unavailable in this workspace, so no existing commit convention can be verified. Use concise, imperative commit subjects, such as `Add inventory validation`.

Pull requests should describe the change, its purpose, and validation performed. Link related issues when available, include screenshots for visible interface changes, and explain any configuration or migration steps.

## Security & Configuration

Keep credentials, API keys, database URLs, and local environment files out of version control. Document required configuration using placeholder values rather than secrets.
