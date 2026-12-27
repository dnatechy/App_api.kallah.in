# KALLAH VCard Studio • V05 DEV

Open [the DEV studio](https://vcard.kallah.in/) with the existing private preview key. The absolute 30-minute limit applies to the whole DEV session, including drafts and activation. Signing in does not extend that limit. The six-digit access key, the separate stand key and the four-digit Admin OTP have distinct purposes. An OTP request expires within five minutes or when access ends, whichever comes first.

## Walkthrough

1. Choose a sample from 21 designs. Audience filters the list. Profession ranks likely matches. The audience narrows the profession list. Preview full screen, step through matches and hide or show the toolbar. Choosing a theme from an existing card shows a private preview before saving any change. A plan controls the features, so owners may reuse any design.
2. An online buyer chooses one or three years. The promotional INR prices before the configurable DEV tax are 365/949 for Individual and 499/1250 for Business. An optional custom address costs INR 100 once. V05 Admin confirmation is a DEV-only payment stand-in. There is no external gateway, charge, subscription debit, SMS or real invoice.
3. A prepaid stand opens Setup only. Its public code is a locator. Customers enter the separate key after scanning. On the server both key and sold state are checked before login and checked again in a transaction during claim. The stored listing selects plan and years. The QR flow leads directly to theme selection after Admin verification. Never use a customer activation code to test the system.
4. Mobile login or registration uses the existing DEV Admin queue via Dairy.activation.admin_login. Check the displayed eight-character device hint against DEV V05 LOGIN and the last four mobile digits. Approve a known request in Admin, then enter the four digits in the originating tab. The OTP adapter discards the upstream token. Follow Admin cooldowns. The VCard session rotates on successful verification.
5. My cards shows channel, plan, visiting ID, publication and expiry. Edit profile, public contact information, a banner, a portrait and a logo, social accounts, categorized posts and articles. The browser compresses uploaded images to WebP. The logo also generates a 64×64 PNG favicon. Drafts and releases store compressed image data. Old HTTPS image references still render. Social posts stay on their platforms. Use an explicit article headline for publishers with opaque URLs. Business posts have stable product numbers, descriptions, search and quote actions in the existing renderer. Only active, supported public post links can play and third-party playback depends on the provider.
6. Saved drafts stay private. A design change reuses the same fields. Preview and release use the same renderer. First publication sets the UTC anniversary once. Republishing leaves the original end date unchanged. Draft revisions guard against stale overwrites. Both the visiting ID and any alias continue to resolve. Save QR uses the permanent address. Production routing and renewal are separate work.
7. VCard Studio intentionally stores no customer profile on GitHub. The protected site domain is canonical for all cards, shares, aliases and new QR codes. Legacy DEV API scan URLs forward to the same IDs. Do not print DEV links for real sales.

## Editing

Tinted fields start with editable examples from the chosen design. Delete or change a value to make it yours. Existing unpublished drafts from the previous editor gain examples where fields were empty. Published snapshots stay unchanged until the next publish. Check all sample details before publishing, especially phone numbers and contact links. Explicit edits and deletions persist. An edited list keeps its order and product numbers across theme changes.

Select a name, contact, photo, social link, post or article on the canvas to focus its field. On a phone the selected input opens under the preview. Type to update text, then save or wait for autosave. Meta information opens optional title, description and keyword controls. DEV emits metadata but stays private and noindex.

The post lookup uses the saved item ID. Some Instagram posts only allow an external link. The private cache contains metadata and temporary URLs. A visible, sufficiently large YouTube tile may take over when the featured player leaves the viewport. The grid supports one automatic YouTube player and up to three muted direct previews. Data saver, reduced motion, the host platform or the browser may block autoplay.

## Operation

The isolated database migration is in mani-baskar/Core_Kallah_Backend v01 at database/v1.1.0/DEV. No shared .env or Passenger edit. Only the DEV DispatcherMiddleware in app/__init__.py mounts vCard beside Dairy. Parent requests use their previous paths. Runtime depends on V05 Flask, PyMySQL, requests, cryptography and the existing Admin adapter. The verified phone stays encrypted in the session for additional approvals. It never supplies the public phone by default. No schema migration.

The domain's existing rewrite points at index.php. This entry loads the private copy of vCard/front.php from ~/private/kallah-vcard-dev/. PHP 8.2 with cURL forwards only VCard traffic to the fixed HTTPS DEV endpoint. Keep the private stage file set to dev, and the independent 32-byte random front.key hex encoded outside the web root. The API reads the same private key. A browser cannot choose the upstream. The allowlist currently enables only DEV. A future stage requires its own separately authorized API, configuration, cookies, assets, database and domain mapping. Changing the stage text alone fails closed. The private service configuration and activation exports belong outside the document root. Keep the application secret backed up, stable and private.

From the DEV API checkout with its Python environment active, use these operator commands. Substitute the exact visiting ID and a unique marketplace order line reference for a real DEV sale. A listing is fixed at reserve time. Never use an order number alone for multiple stands.

```sh
python -m vCard.stock report
python -m vCard.stock reserve DEV-business-02 business 1 50
python -m vCard.stock sell XXX-XXX DEV-order-unique-line
python -m vCard.stock void XXX-XXX
```

Reserve writes a private CSV with the sole printable copy of each high-entropy key. Keep it separate from the QR graphics. Void only an unused unit. A voided or claimed ID must never return to stock. On a private workstation with ReportLab available, generate codes with `python -m vCard.print_qr batch.csv DEV-QR.zip`. All QR URLs omit the activation key. No automated marketplace fulfilment is enabled.

The operating directory is ~/private/kallah-vcard-dev on the verified hosting account. The configuration file has the fields url, password, salt, gate, secret and tax_bps. The private assets folder contains the prepared 21 HTML shells, samples, images and local licensed DM Sans fonts. Preserve that folder across updates. To regenerate on the design workstation with Pillow installed, run `python -m vCard.pack MOTION_CARDS SOCIAL_GALLERY TEMPLATE_ROOT DESTINATION` with the existing approved private collection. Include regular.ttf, bold.ttf and OFL.txt in the destination. Never put the private configuration, print files or keys in the public API source tree. Dotted asset routes are intentionally avoided because the gateway permits only alphanumeric paths, slashes, underscores and hyphens.

## Acceptance and recovery

Run `VCARD_ASSETS=/absolute/path/to/assets VCARD_SCHEMA=/absolute/path/to/01_vcard.sql python -m unittest vCard.tests.test_vcard` from the API root. The SQLite fixture and fake issuer are isolated tests, excluded from the deployed runtime. Validate the actual Admin app with a controlled phone before accepting the release. For rollback compare against the private backup, then restore the previous VCard domain entry, matched Python modules, editor files and HTML shells together. Keep intervening unrelated changes. The shared gateway and app factory were unchanged in this update. Retain the stock, accounts, manifests and publish history. Never repeat initialization on an existing database.
