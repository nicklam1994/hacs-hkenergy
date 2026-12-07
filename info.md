# HK Energy — CLP & TownGas

兩間香港公用事業，一個 HACS 倉庫。

## CLP 中電 (`clphk`)

智能電錶逐小時用電直接寫入 HA 長期統計（能源面板即用），官方階梯電價、燃料調整費、預計電費、帳戶結餘，共約 11 個感測器。

## TownGas 中華煤氣 (`towngas`)

每月用氣量、本期預計、應繳金額、帳戶結餘、錶讀數，共 5 個感測器，附 13 個月歷史。

## 登入方式

| | CLP | TownGas |
|---|---|---|
| 帳號密碼＋一次性驗證碼 | 有（CLP 閘道通常會拒絕，會明確告知） | ✅ 正常使用 |
| 貼上 Token／Cookie | ✅ 正常使用 | ✅ 免密碼選項 |

**CLP** 的密碼登入被 CLP 的閘道（Akamai）封鎖，伺服器端取不到第一個 token，所以預設用貼上 token；CLP 的 refresh token 有效期約 **兩年**，實際上只需貼一次。

**TownGas** 每次新登入都要收 email 一次性驗證碼，所以設定時輸入一次；之後整合每 5 分鐘用 `/Common/RefreshCookies` 續期 20 分鐘 session，**不用再收信**。

詳情見 [README](https://github.com/nicklam1994/hacs-hkenergy-clp-towngas#readme)。
