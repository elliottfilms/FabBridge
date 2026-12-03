# Epic Games account and Fab: what is official, what is not, what is impossible

Short technical report behind the Epic Games button in FabBridge. Everything marked *verified* was exercised in this
project; everything else is stated as unverified. Nothing in the app pretends otherwise.

## 1. What FabBridge does with an Epic account

| Capability | Status |
|---|---|
| Sign in through Epic's own login page in the user's browser (OAuth 2.0 authorization code + PKCE, loopback redirect `http://127.0.0.1:<port>/callback`) | **Implemented and tested** against a local fake OAuth server (state check, PKCE challenge/verifier, token exchange, refresh, server rejection, forged redirect). **Not exercised against Epic's live servers**: that needs an OAuth client id that only the user can register |
| Tokens stored only in **Windows Credential Manager** (`advapi32` `CredWrite/CredRead/CredDelete`, generic credential `FabBridge/EpicGames`) | **Implemented, round-trip verified** on this machine. Never written to settings, database or logs. Non-Windows builds fall back to a session-only memory store and say so |
| Disconnect / reconnect / expired state, shown in the toolbar, status bar and the account dialog | Implemented |
| Password handling | FabBridge never sees it. There is no password field anywhere |

## 2. Official, undocumented, fragile, impossible

**Official (documented by Epic)**
* Epic Online Services (EOS) Web API OAuth 2.0: authorize `https://www.epicgames.com/id/authorize`, token
  `https://api.epicgames.dev/epic/oauth/v2/token`, user info `.../userInfo`, scope `basic_profile`, PKCE supported.
  A *client* (id, optionally secret) must be created by the developer in the Epic Developer Portal. FabBridge ships none and
  asks each user for their own (Settings → Providers), because borrowing another application's id would be impersonation.
* What that token proves: *who the user is* (account id, display name). That is all this scope gives.

**Undocumented / unofficial (works today, can change without notice)**
* Fab's public listing endpoints (`fab.com/i/listings/search`, `/i/listings/{uid}`): metadata and previews, no login.
  Verified live earlier in this project; used read-only with rate limiting and a host allow-list.
* The Epic Games Launcher's local "Custom (socket port)" export target used by Fab/Quixel tooling: the payload schema was
  never verified here, so payloads are saved to the captures folder instead of being trusted.

**Fragile**
* Anything that scrapes the Fab website or reuses the Launcher's private tokens/endpoints (what community tools such as
  fab-downloader style projects do). These break whenever Epic changes the site, may violate the terms of service and put the
  user's account at risk. **FabBridge does not do this** and does not copy that approach.
* Folder watching (the Browser route): robust, but it only sees files the user already downloaded.

**Impossible with what Epic documents**
* Reading the user's Fab library / purchases / ownership through the sign-in above.
* Downloading Fab assets programmatically. No documented API exists for third parties; the `basic_profile` token does not
  authorise it. Therefore `FabProvider.can_download` is `False`, the Download button never appears for Fab and no code path fakes one.

## 3. What the app does for Fab instead (the hand-off)

1. Discover Fab listings (public search or paste a `fab.com/listings/<id>` link): metadata, preview, formats, licence.
2. **Open on Fab** opens the listing. The user gets the files through Fab / the Epic Games Launcher (browser download or Launcher export).
3. FabBridge watches the configured download folder (and the Launcher socket) and offers to import the archive; when the
   user opened a Fab listing just before, the offer says so and the import is linked to that listing (publisher, licence,
   tags, preview).
4. States shown on every Fab item: **Discovered** (seen in search) → **Owned (your note)** (a button the user presses; it
   is their own note, FabBridge cannot verify ownership) → **Downloaded** (files are in the library) → **Imported**
   (an import into Houdini finished) → **In Houdini** (imported in this session).

## 4. Reference projects reviewed (ideas only, no code copied)

* *Quixel_H21 / MegascansPlugin*: confirm the Bridge → Houdini export path is a local socket carrying a JSON asset list;
  FabBridge's launcher receiver follows the same idea but authenticates nothing it cannot verify and never executes received data.
* *fab-downloader style tools*: rely on the user's Epic web session cookies and undocumented endpoints. Rejected for the
  reasons under "Fragile".

## 5. To enable the account button

1. Create a client in the Epic Developer Portal (Product Settings → Clients) with the loopback redirect `http://127.0.0.1`.
2. Paste its client id in Settings → Providers. Press Connect in the Epic Games dialog.
3. Expected result: the toolbar shows your Epic display name; the token sits in Credential Manager under `FabBridge/EpicGames`.
   If Epic's live endpoints differ from the documented ones, the dialog shows Epic's own error text; nothing else is affected.
