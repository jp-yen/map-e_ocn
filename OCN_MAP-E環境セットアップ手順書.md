# OCN MAP-E & PPPoE エミュレーション環境 セットアップ手順書

Debian Linux 上に OCN MAP-E（OCNバーチャルコネクト）および PPPoE の検証環境を構築するためのセットアップ手順書です。  
**最低限の管理ポート設定だけを行って Web ダッシュボードを起動し、残りの設定・起動はすべてブラウザから行う**ことを前提としています。

> [!NOTE]
> 各接続方式の仕様・アドレス設計・内部動作などの詳細は [方針.md](方針.md) を参照してください。

---

## 1. 前提条件

* **OS**: Debian 13 (Trixie) で動作確認済み
* **必須ツール**:
  * **Docker Engine & Docker Compose プラグイン**（`docker compose` が利用可能であること）
  * **`make`**, **`perl`**, **`openssl`**, **`sudo`**（`sudo apt install -y make perl openssl sudo`）
  * *※ 各サーバー機能（BIND9 / Kea / radvd / chrony / PPPoE 等）はすべて Docker コンテナで動作するため、ホスト OS への個別インストールは不要です。*
* **ネットワーク構成**:
  * **管理用 NIC (`MGT_IF`)**: SSH 接続・Web ダッシュボード用のポート（例: `eth0`）
  * **アクセス網側インターフェース (`ACCESS_IF`)**: CE ルーター群を収容する 802.1Q タグ VLAN トランク / Untag ポート（例: `eth1`）
* **実行ユーザー**:
  * `docker` グループに所属した一般ユーザーでの実行を推奨します。

---

## 2. クイックセットアップ（Web ダッシュボード利用・推奨）

```text
[Step 1] map-e.conf を用意し、管理ポート（MGT_IF, MGT_IP, MGT_GW）だけ設定
   ↓
[Step 2] make web-dashboard で Web ダッシュボードを先行起動 (一般ユーザー)
   ↓
[Step 3] ブラウザで http://<サーバー管理IP>:1600/config を開き、WAN・VLAN・各サービスを設定
   ↓
[Step 4] 「🚀 設定を反映する」をクリック → ホスト IF 適用・全コンテナ起動が自動で完了
```

### Step 1: 管理ポートの最小限設定 (`map-e.conf`)

初回はテンプレートから `map-e.conf` を作成し、管理用ネットワークの設定だけを実機に合わせて書き換えます。  
（※ WAN ポートや VLAN 等の項目はデフォルトのままで構いません。後ほど Web UI から設定します）

```bash
cp -n map-e.conf.tmpl map-e.conf
vi map-e.conf
```

```bash
# 管理用ネットワーク設定（実機の管理ポートに合わせて設定）
MGT_IF="eth0"                  # 管理用 NIC 名
MGT_IP="192.168.0.10/24"       # 管理用 IPv4 / プレフィックス長 (CIDR 形式)
MGT_GW="192.168.0.1"           # 管理用デフォルトゲートウェイ
WEB_DASHBOARD_PORT="1600"      # ダッシュボード待受ポート (既定: 1600)
```

> [!IMPORTANT]
> Step 4 で設定を反映する際、`MGT_IF` / `MGT_IP` / `MGT_GW` の内容がホストのネットワーク設定へ適用されます。SSH 接続が切れないよう、実機の管理ポート設定を正しく入力してください。

### Step 2: イメージ準備 ＆ Web ダッシュボードの先行起動

一般ユーザーで `make web-dashboard` を実行します。  
初回は設定ファイル・`docker-compose.yml` の生成、**全コンテナのイメージ取得・ビルド**（数分かかります）、およびダッシュボードコンテナの起動までを自動で行います。

```bash
make web-dashboard
```

> [!NOTE]
> Step 2 で全サービス分のイメージ取得・ビルドを完了させておくことで、Step 4 の Web UI からの初回反映がタイムアウトせず数秒で完了します。

コンテナが起動していることを確認します：

```bash
docker compose ps web-dashboard
```

### Step 3: ブラウザから環境パラメータを設定

ブラウザで以下の URL にアクセスします（またはトップページ `http://<サーバー管理IP>:1600/` 右上の **「⚙ 環境設定」** をクリック）。

```text
http://<サーバー管理IP>:1600/config
```

各タブで環境に合わせて設定を入力します（MAP-E は **1 VLAN 1台収容** です）：

1. **`1️⃣ VLAN` タブ**:
   * **外部接続 Central NAT**: 検証用 CE から外部インターネットへ抜ける必要がある場合のみ IPv4（`NAT4_ENABLED`）や IPv6（`NAT6_ENABLED`）を有効化（いずれも既定: 無効）。
   * **各接続方式の VLAN ID**: 空白区切りで指定（方式間で重複しないように設定）。
     * SLAAC 動的 / DHCPv6-PD 動的 / SLAAC 固定 / DHCPv6-PD 固定 / HGW 配下模擬（動的・固定） / PPPoE
   * **物理・管理 IF 詳細**: アクセス網側インターフェース（`ACCESS_IF`: 例 `eth1`）、外部 DNS（`SYSTEM_DNS`）、NTP（`SYSTEM_NTP`）等を確認。
2. **`2️⃣ PPPoE 設定` タブ**（PPPoE を使う場合）:
   * サービス定義（VRF 閉域の有効/無効など）およびユーザーアカウントをテーブルまたは CSV 一括編集で入力。
3. **`3️⃣ IPoE (MAP-E) 共通` タブ**:
   * 固定 IPv4 方式を使う場合は「固定 IP マッピング」に `VLAN番号` と `固定IPv4/マスク` を登録。
   * 必要に応じて DDNS ホスト名マッピングを登録。
   * 動的 IPv4 プール（`MAPE_DYN_IPV4_POOL`、`/16` 固定）・基幹 IPv6 プレフィックス（`BASE_SUBNET`）・OCN 商用 IPv6 DNS 模擬（`OCN_IPV6_DNS_IPS`）等は下部の折りたたみ「IPoE (MAP-E) 共通パラメータ設定」から変更可能。
4. **`4️⃣ MAP-E 方式設定` タブ**:
   * 通常は既定値のままで問題ありません（各方式のプレフィックス起点等を変更したい場合のみ編集）。

> [!TIP]
> **IPv6 アドレス帯をチェックする CE 機器が繋がらない場合**
> 既定の例示プレフィックス（`5f00:3aa` 等）を拒否する CE 機器の場合は、`3️⃣ IPoE (MAP-E) 共通` タブ下部の `BASE_SUBNET` に OCN バーチャルコネクト割り当て帯（`2400:4050::/30` または `2400:4150::/30` に含まれる任意の `/32`、例: `2400:4050` や `2400:4150`）を設定してください。

### Step 4: 設定を反映して全サービスを起動

画面右上の **「🚀 設定を反映する」** ボタンを押し、確認モーダルで **「反映を実行」** をクリックします。

以下がすべて自動で実行されます：
1. 設定ファイル（`map-e.conf`, `pppoe.conf`, `map-e-static-ip.conf`, `ddns.conf`）の保存
2. `make generate` による全コンテナ設定・証明書・`docker-compose.yml` の再生成
3. ホストの VLAN / dummy インターフェース・sysctl・VRF の即時適用
4. `docker compose up -d` による全サービスコンテナの一括起動

画面に完了メッセージが表示されればセットアップ完了です。

---

## 3. 動作確認

### 1. Web ダッシュボードで確認（推奨）

ブラウザでトップページを開きます：

```text
http://<サーバー管理IP>:1600/
```

* **コンテナ稼働状況**: 全サービスが緑（`UP`）になっていることを確認します。
* **クライアント一覧**: CE ルーターを接続すると、PPPoE / MAP-E の接続状態・払い出し IP・疎通（Ping RTT）が表示されます。
* **診断ツール**: 画面上部から Ping、ルーティングテーブル、インターフェース一覧、ログビューワー、MAP-E 計算ツールを利用できます。

### 2. CLI で確認

```bash
# 全コンテナの稼働状態を確認
docker compose ps

# VLAN サブインターフェース・dummy0 / dummy1 の作成を確認
ip link show
```

> [!NOTE]
> `central-nat` コンテナは `NAT4_ENABLED="0"` / `NAT6_ENABLED="0"`（既定: 無効）でも `Up` 状態で常駐します。無効時は NAT ルールを一切設定せず待機しており、Web UI から有効化した際にそのまま切り替わります。

### 3. ログの確認

* **Web UI（推奨）**: `http://<サーバー管理IP>:1600/tool_logs.html` でサービス別・レベル別に閲覧可能。
* **ホストのログファイル**: `/var/log/kea/kea-dhcp6.log`, `/var/log/mape-provisioning-server.log`, `/var/log/radvd.log`, `/var/log/bind9.log`, `/var/log/pppoe.log` 等を `tail -f` で確認。
* **Docker コマンド**: `docker compose logs -f <サービス名>` で確認。

---

## 4. 日常の運用・よく使うコマンド

### 設定変更や VLAN の追加

セットアップ後の設定変更・VLAN 追加は、ブラウザから `http://<サーバー管理IP>:1600/config` を開いて編集し、**「🚀 設定を反映する」** をクリックするだけで反映されます。

### コンテナ操作・メンテナンス

```bash
# Web ダッシュボードのみ先行起動
make web-dashboard

# 全コンテナの起動 / 停止
make up
make down

# 稼働状態の記録・アーカイブ作成 (STATUS.TXT, MAP-E.tar.xz)
make archive

# 生成された設定ファイル群のクリーンアップ
make clean
```

---

## 5. CUI のみでセットアップ・反映する場合（補足）

Web ダッシュボードを使わず、CLI から直接設定ファイルを編集して反映する手順です。

```bash
# 1. テンプレートから設定ファイルを作成（初回のみ）
cp -n map-e.conf.tmpl map-e.conf
cp -n pppoe.conf.tmpl pppoe.conf
cp -n map-e-static-ip.conf.tmpl map-e-static-ip.conf
cp -n ddns.conf.tmpl ddns.conf

# 2. 必要な設定ファイルを編集
vi map-e.conf

# 3. 設定ファイル・証明書・docker-compose.yml を一括生成（一般ユーザー）
make generate

# 4. ホストネットワーク適用 ＆ 全コンテナ一括起動（要 sudo）
sudo make install
```

> [!TIP]
> 特定のコンテナ設定だけを再読み込みしたい場合は、`make generate` 後に `docker compose restart <サービス名>` を実行します。
