# Changelog

## 1.2.0

- **Update button.** With the optional update helper, MyFolio shows when a new version is out and installs it after a backup. If the new version doesn't start properly, the old one is put back
- The helper is a separate container, because it needs access to Docker. Without it, everything works as before

## 1.1.0

- Choose how often backups are made (every day, week or 30 days) and how long they are kept, up to unlimited. **This starts at weekly, kept for a year.** Version 1.0.0 made one every night and kept 30
- Optional backup password, to restore on another server without the key file
- The time zone is taken from your phone or computer, and can be changed in Settings
- The version is shown in Settings

Older backups still open with the key file.

## 1.0.0

First public version.

- Reads screenshots on your own server: Scotia, Sun Life and Questrade
- RRSP, FHSA, TFSA, RESP and other accounts, with deposits and withdrawals kept apart from growth
- Stocks and funds inside each account
- Remembers which screenshot name belongs to which account
- Encrypted database, nightly encrypted backups, restore and export
- Password, recovery code and optional authenticator code
- Works on phone and computer, with light, dark and five colours
