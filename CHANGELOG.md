# Changelog

## 1.0.1

- Fix hairline-thin UI text: the installer downloaded variable fonts,
  and Qt renders only their default Thin/Light instance. Static
  Fredoka/Outfit weights are downloaded instead, stale variable fonts
  are removed/skipped, and the default body weight is Regular.

## 1.0.0

- First public release.
- Dasma was previously developed as Impasto Files (up to version 5.6.0).
  Settings from the old name are migrated automatically on first run.
