# Security

## Report a problem

Please don't open a public issue. On this repository, go to **Security > Report a vulnerability**. Only the maintainer sees it. Don't include real screenshots, balances or keys.

Fixes go into the newest version only.

## Run it safely

- **Keep it off the internet.** Use it on your home network or over a VPN. Don't forward a port to it.
- Plain `http` isn't encrypted: others on the same network could read what you send. Put it behind an HTTPS proxy when you can, then set `HTTPS_ONLY=1`.
- Turn on the authenticator code in Settings.
- **Keep a copy of `keys/database.key` away from the backups.** Without it, nobody can open the database, or backups made without a backup password, including you. With it, anyone can.
- If you set a backup password, keep it in a password manager. Backups made with it open with that password alone, so make it long.
- Install updates.

## The update helper

It is optional. It has access to Docker, which means full control of the computer it runs on. It opens no port, takes only the words "check" and "update" from the app, and installs only MyFolio's published image, never an older version. Whoever controls that image, or this repository, controls what it installs. Leave the helper out if you don't want to rely on that.

## What is protected

- The database and its backups are encrypted with SQLCipher. The key is in a separate folder.
- The backup password is kept inside the encrypted database, because automatic backups need it.
- Passwords are stored as slow salted hashes and the recovery code as a hash. Sign-in locks for 5 minutes after 5 wrong tries.
- Screenshots are read on your server and deleted once you save. The app makes no outside requests. The optional update helper contacts `ghcr.io` once a day.

## What is not protected

Someone who controls the running server can read the key and the data. Encryption helps when a disk, file or backup is stolen, not when the server is taken over.
