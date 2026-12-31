# Third-party software

MyFolio's own code is under the MIT licence (see `LICENSE`). It uses the software below, which keeps its own licences. The Docker image includes copies of it, so **the image as a whole is not MIT only**.

| Software | Licence | Source |
|---|---|---|
| Flask, Werkzeug, Jinja2, Click, ItsDangerous, MarkupSafe, Blinker | BSD-3-Clause, MIT | https://github.com/pallets |
| gunicorn | MIT | https://github.com/benoitc/gunicorn |
| Pillow | MIT-CMU | https://github.com/python-pillow/Pillow |
| segno | BSD-3-Clause | https://github.com/heuer/segno |
| sqlcipher3 | zlib | https://github.com/coleifer/sqlcipher3 |
| SQLCipher | BSD-3-Clause | https://github.com/sqlcipher/sqlcipher |
| pillow-heif 1.9.0 (code) | BSD-3-Clause | https://github.com/bigcat88/pillow_heif |
| libheif 1.23.7 (inside pillow-heif) | LGPLv3 | https://github.com/strukturag/libheif/tree/v1.23.7 |
| libde265 1.1.3 (inside pillow-heif) | LGPLv3 | https://github.com/strukturag/libde265/tree/v1.1.3 |
| **x265 4.3 (inside pillow-heif)** | **GPLv2** | https://github.com/Multicorewareinc/x265/tree/4.3 |
| Tesseract OCR | Apache-2.0 | https://github.com/tesseract-ocr/tesseract |
| Python | PSF | https://github.com/python/cpython |
| Debian packages in the base image | various, in `/usr/share/doc/*/copyright` | https://sources.debian.org |
| Plus Jakarta Sans (font) | SIL OFL 1.1, in `app/static/font-license.txt` | https://github.com/tokotype/PlusJakartaSans |

The licence texts of the Python packages are inside the image, in each package's `dist-info` folder.
