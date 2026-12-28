# FUTO Backups for Home Assistant (unofficial)

I wanted my Home Assistant backups at [FUTO Backups](https://backups.futo.cloud), just like you can do with Google
Drive. That did not exist the way I wanted it, so I made this integration. You sign in with your FUTO account and FUTO
shows up as a backup location, that's it.

I use it for my own Home Assistant. I also restored one of my own backups on a separate test install and that worked.

This is a hobby project, it is not made or supported by FUTO.

## Install

[![Open this repository in the Home Assistant Marketplace (HACS).](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Metal-Eagle&repository=ha-futo-backups&category=integration)

1. Click the button, download the integration and restart Home Assistant.
2. Now add it with this button, or go to **Settings > Devices & services > Add integration > FUTO Backups**:

   [![Add the integration to Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=futo_backup)
3. Sign in at FUTO and approve the code.
4. Save the recovery key in a password manager and also on paper, outside your house. If you lose it nobody can open
   your backups, not me and not FUTO.
5. Go to **Settings > System > Backups**, turn on **FUTO Backups** and choose how many backups you want to keep.

Please try a restore or a download once, before you count on it.

You need Home Assistant 2026.10.4 or newer, on a 64-bit Intel/AMD or ARM machine. If the first button does not work, add
`https://github.com/Metal-Eagle/ha-futo-backups` as a custom repository in HACS (type: Integration). Or just copy
`custom_components/futo_backup` to `/config/custom_components/`.

## What it does

- Your backups are encrypted on your own machine with [restic](https://restic.net), before anything goes to FUTO. The
  integration downloads restic once and checks it.
- Home Assistant decides which backups to keep. If it deletes one, it is gone at FUTO too.
- You get sensors for every backup in your FUTO account, so also for your server or Immich: the status, last backup,
  size and duration. And one that tells you when a backup is overdue, if FUTO knows the schedule. They update every 15
  minutes.

*Last backup* is the last attempt, so look at *Status* to see if it actually worked.

## Restore on a new machine

Install the integration, choose **Open an existing backup** and enter your recovery key. Your old backups are back in
the list and you can restore them.

No Home Assistant at all? It is a normal restic repository, and the recovery key (capitals, with the dashes) is the
password.

## Good to know

- The integration makes its own FUTO token and signs you out after that. The token can only use backups and report how
  they went, but FUTO has no way to limit it to one backup. So it can also write to your other backups, it just can't
  read the ones made with another key.
- The token and the recovery key are stored in Home Assistant like with any other integration. Anyone who can read your
  Home Assistant files can read them.
- If you remove the integration, your backups stay at FUTO. Delete them there yourself, and also the token under
  *API tokens*.

## Problems or ideas

Open an [issue](https://github.com/Metal-Eagle/ha-futo-backups/issues) and add the log of Home Assistant please.

If you want to change something in the code: `pip install -r requirements_test.txt`, put `restic` and `rest-server` on
your PATH and run `pytest tests -n 4`.

## License

My code is [MIT](LICENSE). The icon is not mine, it is the FUTO Backups icon (I only resized it) and it has
[FUTO's own license](custom_components/futo_backup/LICENSE-ICON), for non-commercial use only.
