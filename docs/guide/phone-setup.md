# Enter upload keys from a phone

[Back to Uploads](uploads.md)

**Availability:** temporary **Setup Wi-Fi** is part of CardputerZero releases from 1.5.21. The currently published DIY Pi 1.5.18 package uses the **existing Wi-Fi** method below. Temporary-network controls described for a DIY Pi apply only to a later package that includes this feature.

Open **Settings > Keys > Set up from a phone or PC**. On a DIY Pi, the last row name is **Phone / PC setup**. With a version that includes temporary setup, you can use your existing home network or a temporary **Setup Wi-Fi** network. The temporary network requires built-in Wi-Fi with access-point support and operating-system permission to create a protected hotspot. USB scanning adapters are not used for it.

Before switching networks, sign in to the services you use on your phone and find their API keys. WiGLE needs **both API Name and API Token**, or its complete **Encoded for use** value. WDGWars and Wardrift each use their own API key. See [Getting your keys](uploads.md#getting-your-keys). You can configure one service or all three; these are API keys, not your account passwords.

## Use your existing Wi-Fi

1. Join the device to your home network in **Settings > Home Wi-Fi**. Join your phone to the same network.
2. Open **Settings > Keys**, then the phone setup row.
3. Scan the page QR with the phone camera. It opens the local setup page and fills in the temporary PIN.
4. If the camera cannot open it, type the complete **http://** address shown on the device, including the port, into your browser. Enter the six-digit PIN. On a DIY Pi, hold **K3** and choose **Address and PIN** to read the address.
5. Paste your keys, tap **Save keys**, and wait for **Keys saved**. Close setup on the device when finished.

A guest network may prevent devices from reaching one another even when both show the same network name. Use a trusted network without client isolation, or the temporary network below. The setup page uses local HTTP; only use a network you trust.

## Use temporary Setup Wi-Fi

1. Stop Wardrive, Recon, radio tools and node work. Open **Settings > Keys**, then the phone setup row.
2. Press **W** for **Setup Wi-Fi**. On a DIY Pi, hold **K3** and choose **Setup Wi-Fi**. Read the message and select **Start**. The operating system may ask for its own authorization before the device temporarily leaves Home Wi-Fi. On Gh0st, use its normal permission dialog; declining or a **Never** setting leaves Wi-Fi unchanged. Quartermaster and the phone page never ask for your system password. On other installations, the existing system policy must already allow this action; if it does not, use the existing-network method.
3. Wait for **1. Join setup Wi-Fi**. Scan this **Wi-Fi QR** and accept the phone's request to join `Quartermaster-…`. The name and WPA2 password change for each session. If the camera cannot join it, open the phone's Wi-Fi settings, select that exact network name and type the password displayed on the device. On a DIY Pi, **Address and PIN** shows the network details during this first step.
4. If the phone reports **No internet**, choose its option to stay connected or use the network anyway. This is expected when the device has no other internet connection. Keep the phone connected to `Quartermaster-…` while entering keys.
5. Press **OK** on the device to show the **page QR**, then scan that second code. A Wi-Fi QR joins a network; it does not also open a web page. You can press **OK** again to return to the Wi-Fi QR.
6. If the page does not open, use Safari, Chrome or your normal browser and type the complete numeric **http://** address displayed in step 5, including its port. Enter the displayed PIN. Do not change `http://` to `https://`. An automatic captive-portal pop-up is not required and may not appear.
7. Paste the API keys and tap **Save keys**. Wait for **Keys saved**. Blank fields keep existing saved keys. A rejected form leaves every key unchanged; correct the reported field and submit again.
8. Close setup on the device with **Esc** or **K2**. In the DIY address view, the first **K2** returns to the QR; press **K2** again to close setup. Wait for Wi-Fi cleanup, then return your phone to its normal network. The device tries to restore the previous saved connection when it still exists and no newer connection or deliberate disconnect has replaced setup. If it started offline, setup does not choose a home network; the operating system's normal automatic connection policy still applies. Check **Home Wi-Fi** if the device does not reconnect.
9. Once the device has internet access, open **Settings > Keys** and test each service with **T**, or **K3 > Test** on a DIY Pi. Saving on the temporary network does not verify that a service accepts the key. Upload behavior continues to follow **Settings > Send logs**.

Keep the setup screen open until you finish. The page and temporary network expire after 15 minutes while the app is running. Sleep or an OS pause can delay cleanup; close setup explicitly before putting the device away. If the app crashes or the OS stops it, the temporary network is removed when its connection closes, and the operating system decides whether to reconnect automatically. Exact restoration is not guaranteed after a crash. Close and reopen setup for a new network, password, PIN and browser session. Five wrong PINs lock the page until you reopen it. Saved keys are masked when displayed; keep the QR, password and PIN private while setup is open.

The setup page saves keys locally. Its service tests and log-upload action are unavailable while temporary Wi-Fi is active. Automatic log uploads still follow **Settings > Send logs**. If another internet connection is present, the operating system may share that connection with the phone. After closing setup, use the normal key tests to confirm internet access and service acceptance. New package prerequisites must be installed by the system package manager if the existing in-app updater reports that dependencies are missing.

## If setup does not work

| What you see | What to do |
| --- | --- |
| **System authorization was denied or is unavailable** | The operating system did not authorize this attempt. Use the existing-network steps above. Quartermaster does not change system permissions or retry the request automatically. Once cleanup finishes, choose **Same-network page** in the actions menu, or press **L** on the Cardputer. |
| **The OS did not permit protected setup Wi-Fi** | The system's network policy does not allow this operation. Use the existing-network steps. Reopening the page does not change OS permissions. |
| **Setup Wi-Fi activation or DHCP failed**, or a missing system tool | Check Home Wi-Fi and use the system package manager to repair the installed dependencies. Authorization alone does not establish that the radio or DHCP has started. |
| **Built-in Wi-Fi cannot create a setup network** | Use Home Wi-Fi and the existing-network steps. A USB scanner is not substituted automatically. |
| **Built-in Wi-Fi is off or busy** | Finish the pending network operation and check Home Wi-Fi, then reopen setup. |
| Phone joined, but the page will not open | Confirm the phone is still on the displayed `Quartermaster-…` network, use the second QR or the exact HTTP address, and keep setup open on the device. A VPN or a phone feature that abandons networks without internet may need to be paused for this local connection. |
| **Setup expired** or an old browser tab no longer works | Reopen setup on the device and scan its new code. An old PIN, cookie or form cannot unlock the new session. |
| **Wi-Fi restoration is unconfirmed** | Open **Settings > Home Wi-Fi** and check or rejoin the saved network before testing keys or uploading. Do not assume that seeing a saved profile means internet has returned. |
| **Could not save. Check the device storage** | Free space or repair storage on the device, then submit again. The page did not confirm a successful save. |

Automated tests cover the network lifecycle and local HTTP requests. Joining with real Android/iPhone cameras, actual DHCP delivery, Wi-Fi restoration and reception on each supported image still require physical acceptance. A software test is not a confirmation that a particular phone and radio have completed those steps.
