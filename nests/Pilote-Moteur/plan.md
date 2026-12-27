# Plan — Pilote-Moteur

1. Decouper `driver/kotor2_driver.py` en quatre sous-modules internes sous `driver/` (`_win32_input.py`, `_vision_ui.py`, `_telemetry.py`, `_macros_nav.py`) re-exportes integralement par `driver/kotor2_driver.py`.
2. Ajouter des tests unitaires dedies aux conversions multi-ecran/DPI et aux macros UI (`dismiss_popup`, `select_feat`, `new_game`).
