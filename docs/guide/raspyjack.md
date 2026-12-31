# Quartermaster in RaspyJack

[Back to the guide](README.md)

RaspyJack can open Quartermaster from its own menu on a Pi with the Waveshare 1.44inch or 1.3inch LCD HAT. RaspyJack carries its own copy of Quartermaster, so a new Quartermaster release reaches this menu only after RaspyJack includes it. The 1.5.17 copy is prepared in [RaspyJack pull request 132](https://github.com/7h30th3r0n3/Raspyjack/pull/132). Until that is merged, a RaspyJack update does not bring 1.5.17.

## Install or update it

1. Check that RaspyJack's own menu and joystick work.
2. Quit Quartermaster if it is open. Stop and save any wardrive first.
3. Update RaspyJack completely, the way its own instructions say. The menu, screen driver and Quartermaster entry must come from the same version.
4. On the HAT, open **Payload > Reconnaissance > Quartermaster**.
5. Accept the install or update when it asks. This needs an internet connection and can take a few minutes.
6. When Quartermaster opens, check the version in **Settings > About**.

From 1.5.17, **Settings > Check for updates** can also install newer Pi versions from inside the app. RaspyJack keeps a newer official version and does not put its older copy back.

## Use it

- The joystick or **K1** selects, **K2** goes back, a tap on **K3** goes home, and holding **K3** opens the actions.
- To return to RaspyJack, go to Quartermaster's home screen, press **K2**, choose **Quit** and confirm.
- Your logs are in `~/quartermaster/logs` for the login that runs it. Its settings are kept between starts.
- Do not run a second copy of Quartermaster at the same time.

## 6 GHz

RaspyJack does not set the Pi's Wi-Fi country, and it does not read `quartermaster.txt`. Set the country with the command in [Turn on 6 GHz on a DIY Pi](new-features.md#turn-on-6-ghz-on-a-diy-pi).

## If something goes wrong

| What you see | What to do |
| --- | --- |
| Quartermaster is active | Stop and save, quit the open copy, then try again. |
| Update installed. Waiting for radio cleanup. | Wait a minute, then open it again. |
| Pi display link missing, or a blank screen | Update RaspyJack completely, then accept the Quartermaster update again. |
| Nothing appears after 45 seconds | RaspyJack returns to its menu. **K2** cancels sooner. See [DIY troubleshooting](../diy.md#troubleshooting). |
