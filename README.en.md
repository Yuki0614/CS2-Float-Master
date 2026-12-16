# CS2 Float Master

[简体中文](README.md) · **English**

CS2 Float Master is a Windows web app for calculating CS2 trade-ups, connecting to Steam inventories, and sourcing materials from BUFF. It runs locally, and the web interface is in Simplified Chinese.

## Quick start

### Windows portable edition

Download the Windows x64 ZIP from [GitHub Releases](https://github.com/Yuki0614/CS2-Float-Master/releases/latest). Extract the entire ZIP, then double-click `Start CS2 Float Master.cmd`. The archive includes Python and Node.js. The launcher chooses an available port and opens your browser. Browser-based BUFF sign-in requires Microsoft Edge. Press Ctrl+C to stop the workbench.

### Run from source

- Python 3.10 or later
- Node.js 22 or later, with npm
- Microsoft Edge for browser-based BUFF sign-in

Open PowerShell in the project directory and run the following command.

```powershell
.\start.ps1
```

The script installs missing Python and Steam GC bridge dependencies and opens the [local workbench](http://127.0.0.1:8776/). Press Ctrl+C to stop the server. If port 8776 is in use, choose a free port. For example, run `.\start.ps1 -Port 8777` and open the [matching address](http://127.0.0.1:8777/).

To build the portable package on Windows, run `py -m scripts.build_portable --version 1.0.0`. The ZIP and its SHA-256 checksum will be written to `dist/`.

## Screenshots

The target-float trade-up page uses an example inventory to show a target preview, matching materials, and possible outputs.

![Target-float trade-up page with target, materials, and possible outputs](docs/screenshots/target-float-tradeup.png)

The skin catalog lists each collection's skins, rarities, and float ranges.

![Skin catalog with a collection and its float ranges](docs/screenshots/skin-catalog.png)

## Features

| Page | What you can do |
| --- | --- |
| Target Float Trade-up (特殊磨损合成) | Select an inventory account and a target skin, then enter the desired float and precision. Review materials, inventory locations, possible outputs, and their probabilities before submitting a trade-up through Steam GC. |
| Steam GC | Sign in with your Steam account and password, and complete Steam Guard when prompted. Switch between saved inventory accounts or sign out and remove the current account's token. |
| BUFF Materials (BUFF 配料) | Search listings and choose the receiving Steam account. Select an available payment method for each item and review the total including fees before confirming. Open the payment page or scan the QR code when prompted, then check payment status and send the trade offer from the BUFF mobile app. |
| Purchase History (购买记录) | View confirmed purchases and trade-up results. Once all ten materials have arrived, verify them against the inventory and execute the trade-up. Save the receiving account on the Steam GC page before executing a record. |
| Database (数据库) | Search skins, collections, and weapon cases, check float ranges, and update the catalog online. |
| Manual 10-to-1 (指定 10 合 1) | Enter or paste ten item names and floats to see all possible outputs, their floats, and their probabilities. When pasting, use one item name and float per line. |

Target-float searches use `float32` arithmetic. A result must fall within `[target float, target float + precision)`. **Find one** (计算一件) stops at the first match. **Find all combinations** (计算所有组合) keeps looking for groups with no shared materials, sampling up to five times per group.

The bundled skin catalog is generated from ByMykel's [CSGO-API](https://github.com/ByMykel/CSGO-API). [Upstream MIT license](data/database/CSGO-API-LICENSE.txt)

### Recovering a timed-out purchase

Check BUFF's official purchase history before placing another order. Pending batches remain available in Purchase History (购买记录) after a restart.

- Use 核对付款 to check a known bill. If the bill ID is missing, copy it from BUFF and select 补录并核对. The app verifies the listing, receiving account and game before saving the ID.
- Allow time for delayed orders to appear. Only select 已核实未生成订单 after confirming that no order was created. This ends the local check without cancelling or retrying the order.
- Resolve the latest batch before buying more. Confirmed materials remain available for 补齐上次购买 after a partial purchase.

## Local data

The server listens on the local machine only. Windows encrypts Steam login tokens and BUFF cookies. The app stores them alongside the dedicated BUFF browser profile and purchase history in `data/private/`. Git excludes these files through [.gitignore](.gitignore). Keep that directory on your machine when publishing the project.

## Tests

Run the following commands from the project directory.

```powershell
py -m pip install -r requirements.txt pytest
py -m pytest -q
npm.cmd --prefix gc_bridge ci
node --test 'gc_bridge/*.test.js'
```
