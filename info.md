# HK Energy — CLP & TownGas

一個整合，兩間香港公用事業。

| 服務 | 內容 |
|------|------|
| **CLP 中電** | 智能電錶逐小時用電直接寫入能源面板，官方階梯電價、燃料調整費、預計電費、帳戶結餘 |
| **TownGas 中華煤氣** | 每月用氣量、本期預計、應繳金額、帳戶結餘、錶讀數 |

裝一次，然後按需要加入各項服務。兩者是獨立的 config entry，中電 token 過期不會拖死煤氣。

## 登入方式

| | CLP | TownGas |
|---|---|---|
| 帳號密碼＋一次性驗證碼 | 有（CLP 閘道通常拒絕，會明確告知「不是密碼錯」） | ✅ 正常使用 |
| 貼上 Token／Cookie | ✅ 正常使用 | ✅ 免密碼選項 |

**中電**的密碼登入被 CLP 的閘道（Akamai）封鎖，伺服器端取不到第一個 token，所以預設用貼上 token；CLP 的 refresh token 有效期約 **兩年**，實際上只需貼一次。

**煤氣**每次新登入都要收 email 一次性驗證碼，設定時輸入一次；之後整合每 5 分鐘用 `/Common/RefreshCookies` 續期 20 分鐘 session，**不用再收信**。HA 停機太久 session 會死，重新驗證要再收一次碼。

## 實體

- CLP：11 個 `sensor.clp*`，統計 id 保留 `clphk:` 前綴（能源面板已引用，改名會斷歷史）
- TownGas：5 個 `sensor.zhong_hua_mei_qi_*`

## 服務

`hk_energy.refresh_clp_tariff` — 即時重新抓取 CLP 官方電價並刷新所有中電實體。

詳情見 [README](https://github.com/nicklam1994/hacs-hkenergy-clp-towngas#readme)。
