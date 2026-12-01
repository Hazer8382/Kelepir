# Test reference configuration

The test-suite was written against this configuration: an example profile with a price band,
a budget, favourite models and a reference city for the distance rule. It is NOT what the app
ships with: `config/` holds the generic defaults (no base city, 500.000-2.000.000 TL, no budget,
no favourites), and every user sets their own values in the setup wizard (`data/profile.yaml`).

`tests/conftest.py` points `KELEPIR_CONFIG_DIR` here, and the tests that read config files
directly use this folder. `tests/test_public_defaults.py` checks the shipped `config/`.
