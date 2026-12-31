<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.png">
  <img src="docs/images/logo-light.png" alt="MyFolio" width="150">
</picture>

**See whether your savings are growing, from screenshots, on your own server.**

A private, self-hosted tracker for RRSP, FHSA, TFSA and RESP accounts.

[![Tests](https://github.com/NNVSEK/MyFolio/actions/workflows/tests.yml/badge.svg)](https://github.com/NNVSEK/MyFolio/actions/workflows/tests.yml)
[![Version](https://img.shields.io/github/v/tag/NNVSEK/MyFolio?label=version&color=23C6A1)](CHANGELOG.md)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-1C5273)](LICENSE)

[Install](#install) · [Update](#update) · [Security](#security-and-backups) · [Questions](#questions) · [Changelog](CHANGELOG.md)

<img src="docs/images/hero.jpg" alt="The MyFolio dashboard on a computer and a phone" width="900">

<sub>All names and amounts in these pictures are invented.</sub>

</div>

## Why

Banks and brokers each show their own balance, and copying the numbers into a spreadsheet gets old. With MyFolio you take a screenshot, check what it read, and save. You get one history for all your accounts, and it shows what you gained apart from what you deposited.

- **No cloud and no AI.** Pictures are read on your server by Tesseract OCR. The app makes no outside requests.
- **No bank passwords.** It never connects to your bank.
- **You confirm every number** before it is saved.

## Features

- **Reads screenshots** from Scotia, Sun Life and Questrade, including iPhone HEIC files. It checks that the amounts add up to the total on the screen
- **Remembers names**, so the next screenshot goes to the right account
- **Lines for each account**, in dollars or percent, with deposits and withdrawals marked
- **Real growth:** deposits and withdrawals never count as gains or losses
- **Stocks and funds** inside each account, with units, average cost and profit
- Monthly gain or loss, best and worst, split by type or source, and goals
- **Phone and computer**, light and dark, five colours
- Export your data, and restore from a backup

| The whole dashboard | Stocks and funds in one account |
|---|---|
| <img src="docs/images/dashboard.jpg" alt="Dashboard with growth, monthly results, split and goals"> | <img src="docs/images/account.jpg" alt="An account page with its value and four holdings"> |

<img src="docs/images/phone.jpg" alt="On a phone: checking a screenshot, history, and settings">

<details>
<summary>Light theme</summary>
<img src="docs/images/light.jpg" alt="The dashboard in the light theme">
</details>

## How it works

1. **Upload** one or more screenshots with the **+** button.
2. **Check** the values, the date and the account. New accounts can be created on the spot.
3. **Save.** The numbers join your history and the picture is deleted.

## Install

You need a 64-bit Intel or AMD computer or NAS with Docker and Docker Compose.

```sh
mkdir myfolio && cd myfolio
curl -O https://raw.githubusercontent.com/NNVSEK/MyFolio/main/docker-compose.yml
curl -o .env https://raw.githubusercontent.com/NNVSEK/MyFolio/main/.env.example
```

Set your time zone in `.env`, then start it:

```sh
docker compose up -d
```

Open `http://your-server:8085`. You choose a password, save your recovery code, and can turn on an authenticator code.

**Then copy `keys/database.key` somewhere safe, away from the server.** Without it, your data and backups can't be opened.

| Setting in `.env` | Default | What it does |
|---|---|---|
| `TZ` | `Etc/UTC` | Time zone, such as `Europe/London` |
| `PORT` | `8085` | The port MyFolio opens on |
| `HTTPS_ONLY` | `0` | Set to `1` only once MyFolio is behind HTTPS |

## Update

```sh
docker compose pull
docker compose up -d
```

Make a backup in Settings first. Your data stays in the `data` and `keys` folders. See the [changelog](CHANGELOG.md) for what is new.

## Security and backups

- The database and its backups are encrypted with SQLCipher. The key is in a separate folder.
- A backup is made every night and the newest 30 are kept in `data/backups`. Copy that folder to another device too.
- Keep the key and the backups in different places. Someone with both can read everything.
- **Use MyFolio at home or over a VPN. Don't open it to the internet.**
- Plain `http` isn't encrypted on your network. See HTTPS below.

More in [SECURITY.md](SECURITY.md), including how to report a problem privately.

<details>
<summary><b>HTTPS with a reverse proxy</b></summary>

Point your proxy (Nginx, Caddy or your NAS's own) at port 8085, then set `HTTPS_ONLY=1` in `.env` and run `docker compose up -d`. For Nginx, the site block needs:

```nginx
location / {
    proxy_pass http://127.0.0.1:8085;
    proxy_set_header Host $http_host;   # needed, or saving is refused
    proxy_read_timeout 180s;
    client_max_body_size 80m;
}
```

</details>

## Questions

<details>
<summary><b>Which screens can it read?</b></summary>

- **Scotia:** the investments list with account names and balances
- **Sun Life:** the personal investments list
- **Questrade:** the account home screen (set the summary to **Combined in CAD**) and the Positions tab

They must be in English and from a phone. For other banks it tries to find names and amounts, and you can correct them or type values by hand. Banks change their apps, so a layout can stop working.

</details>

<details>
<summary><b>Does it get stock prices?</b></summary>

No. It stays offline, so prices and values come only from your screenshots.

</details>

<details>
<summary><b>I forgot my password</b></summary>

Use the recovery code on the sign-in page. Without the password or the code, there is no way in.

</details>

<details>
<summary><b>Can my family use it too?</b></summary>

Not in one install yet. For now it has one user.

</details>

<details>
<summary><b>Can I use it on my phone?</b></summary>

Yes. Open it in your phone's browser and add it to your home screen.

</details>

## Contributing

Issues and pull requests are welcome. **Never attach a real screenshot, balance, key or database.** To support another bank, describe the layout with invented names and amounts.

To try your changes with invented data on port 8086:

```sh
docker compose -f docker-compose.test.yml up -d --build
```

To run the tests, with Python 3.13 and Tesseract installed:

```sh
pip install -r requirements.txt pytest
python -m pytest
```

## Licence

[MIT](LICENSE). Included software keeps its own licence, listed in [THIRD-PARTY.md](THIRD-PARTY.md).

MyFolio is not affiliated with, or endorsed by, any bank or broker. Their names are used only to say which screenshots it can read. MyFolio does not give financial advice.
