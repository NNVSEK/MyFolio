# MyFolio

A private, self-hosted tracker for RRSP, FHSA, TFSA and RESP accounts. Upload a screenshot from your bank or broker, confirm the numbers, and see whether each account is growing. Text is read on your own server and nothing is sent anywhere.

## Install

Copy `docker-compose.yml` and `.env.example` to a folder on your server, rename the second to `.env`, set your time zone, then run `docker compose up -d` and open `http://your-server:8085`.

To update: `docker compose pull && docker compose up -d`

## Test version

Invented data, an amber banner, port 8086, and its own `test-data` and `test-keys` folders.

`docker compose -f docker-compose.test.yml up -d --build`

`Reset demo` fills it with invented accounts. `Restart setup` goes back to the first-time setup.

## Security

- The database and its backups are encrypted with SQLCipher. The key is `database.key` in the keys folder.
- **Keep a copy of `database.key` somewhere safe, away from the backups.** Without it, neither the database nor the backups can be opened.
- Encryption protects a stolen file or backup. It doesn't protect against someone who controls the running server.
- Use it at home or over a VPN only. Set `HTTPS_ONLY=1` once it is behind HTTPS.
- Lost password: use the recovery code on the sign-in page.

## Tests

```
pip install -r requirements.txt pytest
python -m pytest
```

## Licence

MIT, see `LICENSE`. Included software keeps its own licence, see `THIRD-PARTY.md`.

MyFolio is not affiliated with, or endorsed by, any bank or broker. Names are used only to say which screenshots it can read.
