# bear-den-files: the Bear Den Cloud page in Home Assistant

A sidebar page (admins only) for the `bear_den_cloud` Samba share (`/mnt/usb1/bear_den_cloud` on the 8gigapi):
browse folders, drag and drop files or whole folders to upload, download, rename, make folders and delete.
Delete moves things to `.bear-den-trash/<date>/` on the share, so a slip can be undone (the page hides dot names).

HA's container only sees `/config`, so the work is split in two:

- `bear_den_files.py` + `bear-den-files.service`: a small stdlib HTTP service on the Pi, `127.0.0.1:8773` only, runs as
  `matt` (files come out owned like Samba's). Every call needs the token in `~/bear-den-files/token`. Refuses paths
  outside the share and dot names; uploads go to a hidden `.part` file and are renamed when complete; a name that's
  taken gets ` (1)` etc.
- `custom_components/bear_den_files/`: the HA side. Registers the "Bear Den Cloud" panel (`www/panel.js`) and
  `/api/bear_den_files/*` views that need an HA admin login and forward to the service with the token. Downloads use
  HA signed paths. Config: `packages/bear_den_files.yaml`, token as `bear_den_files_token` in `secrets.yaml`.

Install on the 8gigapi:

    mkdir -p ~/bear-den-files && cp bear_den_files.py bear-den-files.service ~/bear-den-files/
    python3 -c "import secrets; print(secrets.token_urlsafe(32))" > ~/bear-den-files/token; chmod 600 ~/bear-den-files/token
    sudo cp ~/bear-den-files/bear-den-files.service /etc/systemd/system/ && sudo systemctl daemon-reload
    sudo systemctl enable --now bear-den-files
    docker cp custom_components/bear_den_files homeassistant:/config/custom_components/
    # add bear_den_files_token to secrets.yaml, copy ../packages/bear_den_files.yaml, check config, restart HA

Filebrowser was tried first (2026-12-11) and removed: the project was archived on 2026-09-01 with known unfixed
security issues.
