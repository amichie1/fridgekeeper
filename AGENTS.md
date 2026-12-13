# FridgeKeeper

- Review local changes first. Keep the Obsidian plugin in plain JavaScript at the root. Its manifest is the only release version source. Use matching bare numeric tags for BRAT after checking remote tags.
- Preserve plugin settings, unknown inventory fields, IDs, applied jobs and SQLite jobs. The vault owns inventory until explicit activation. After activation SQLite owns inventory and the original vault file stays untouched. Keep migrations additive and test on temporary data.
- Run node --test and python -m unittest discover -s tests using the README dependencies. Mock OCR and Ollama. Validate Compose with dummy credentials and config --quiet.
- Keep deployment in Compose. Never check in tokens, photos, vault contents or databases. Never delete persistent volumes. Obtain explicit approval before production access, pushes or publishing.
