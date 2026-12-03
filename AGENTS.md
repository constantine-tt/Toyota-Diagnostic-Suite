# Project Instructions — Toyota Diagnostic Suite

## Release & Git Workflow
- ΜΗΝ αλλάζεις το `APP_VERSION` (`desktop/src/toyota_studio.py`, `desktop/src/toyota_gui_extensions.py`, `installer/installer.py`), ΜΗΝ δημιουργείς git tags και ΜΗΝ κάνεις GitHub Releases (`gh release create`) εκτός αν ο χρήστης το ζητήσει ρητά με τη λέξη `"RELEASE"`.
- Κράτα όλες τις ενδιάμεσες αλλαγές ως απλά git commits στο branch `dev` (και push με `git push origin dev`), μόνο αφού περάσουν όλα τα unit tests:
  ```powershell
  python -B -m unittest discover -s desktop/tests -t desktop/tests -v
  ```
- Αν χρειάζεται τοπική δοκιμή, κάνε μόνο τοπικό build ή τρέξε απευθείας το `desktop/src/toyota_studio.py` χωρίς publish / tag / release.
- Κάθε φορά που χτίζονται τοπικά τα executables (`Toyota Diagnostic Studio.exe`, `TDS_Setup.exe`, `installer/app_payload.zip`), τοποθέτησέ τα πάντα στον ριζικό φάκελο του project (`C:\Users\tsavman\desktop\obd\`) και στο `installer\app_payload.zip` (είναι ήδη στο `.gitignore`).
- Μόνο όταν επιβεβαιωθούν οι δοκιμές στο αυτοκίνητο και ζητηθεί ρητά `"RELEASE"`, γίνεται merge `dev -> main`, version bump, EXE/Setup build, tag και `gh release create`.

## Progress Tracking & Session Context
- **Στην αρχή κάθε session**: Διάβαζε ΠΡΩΤΑ το `PROGRESS.md` για να πάρεις την τρέχουσα κατάσταση, τα πρόσφατα changes και τον χάρτη αρχείων. ΜΗΝ σκανάρεις ολόκληρο το project από την αρχή — άνοιγε στοχευμένα μόνο τα αρχεία που αφορούν το task.
- **Μετά από κάθε εργασία / πριν από commit**: Ενημέρωνε πάντα το `PROGRESS.md` (κρατώντας το σύντομο και δομημένο) με:
  - Τρέχουσα κατάσταση (branch, commit/WIP, κατάσταση unit tests, αν εκκρεμεί δοκιμή στο αυτοκίνητο).
  - Τι ολοκληρώθηκε (σύντομη περιγραφή, αρχεία που άλλαξαν, βασικά symbols/αλλαγές).
  - Επόμενα βήματα / ανοιχτά ζητήματα.
- **Συντήρηση**: Κράτα τον χάρτη αρχείων στο `PROGRESS.md` ενημερωμένο όταν προστίθενται ή μετονομάζονται modules, και σύμπτυξε παλιά entries ώστε το αρχείο να παραμένει γρήγορο στην ανάγνωση.
