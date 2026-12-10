// =========================================================================
// mape-calc-core.js — MAP-E 純粋計算コアロジック
//   MapeCommon.pm / mape_calc.py / RFC 7597 Section 6.2 準拠
//   ブラウザ・Node.js 双方から利用可能
// =========================================================================

function calcPsidFromVlan(vlan) {
  return ((parseInt(vlan, 10) - 1) % 63) + 1;
}

function calcBmrRuleV4Prefix(poolNet, vlan) {
  const v4SubIdx = (parseInt(vlan, 10) - 1) % 16;
  const oct2 = (v4SubIdx * 16) & 0xf0;
  const poolOcts = poolNet.split(".");
  return `${poolOcts[0]}.${poolOcts[1]}.${oct2}.0`;
}

function ipv4ToHexHextets(ipv4) {
  const parts = ipv4.trim().split(".");
  if (parts.length !== 4) return "";
  const hex = parts.map((p) => {
    const n = parseInt(p, 10);
    return isNaN(n) ? "00" : n.toString(16).padStart(2, "0");
  });
  return `${hex[0]}${hex[1]}:${hex[2]}${hex[3]}`;
}

function calcBrIpv6(brPrefix, brIpv4) {
  const hexPart = ipv4ToHexHextets(brIpv4);
  if (!hexPart) return "";
  const cleanPrefix = brPrefix.trim().replace(/:+$/, "");
  return `${cleanPrefix}::${hexPart}`;
}

// IPv6 アドレス文字列を展開 8 hextet 配列に正規化する
function expandIpv6Hextets(addrStr) {
  const clean = (addrStr || "").split("/")[0].trim();
  if (!clean) return ["0000", "0000", "0000", "0000", "0000", "0000", "0000", "0000"];
  if (clean.includes("::")) {
    const [leftRaw, rightRaw] = clean.split("::");
    const left = leftRaw ? leftRaw.split(":") : [];
    const right = rightRaw ? rightRaw.split(":") : [];
    const fillCount = Math.max(0, 8 - left.length - right.length);
    const middle = new Array(fillCount).fill("0");
    return [...left, ...middle, ...right].slice(0, 8).map((h) => h.padStart(4, "0").toLowerCase());
  }
  const parts = clean.split(":");
  while (parts.length < 8) parts.push("0");
  return parts.slice(0, 8).map((h) => h.padStart(4, "0").toLowerCase());
}

// RFC 5952 準拠で 8 hextet 配列を圧縮表記に整形する
function compressIpv6Hextets(hextets) {
  const nums = hextets.map((h) => parseInt(h, 16) || 0);
  let bestStart = -1;
  let bestLen = 0;
  let curStart = -1;
  let curLen = 0;

  for (let i = 0; i < 8; i++) {
    if (nums[i] === 0) {
      if (curStart === -1) curStart = i;
      curLen++;
      if (curLen > bestLen && curLen >= 2) {
        bestStart = curStart;
        bestLen = curLen;
      }
    } else {
      curStart = -1;
      curLen = 0;
    }
  }

  const shortHex = nums.map((n) => n.toString(16));
  if (bestStart === -1) return shortHex.join(":");
  const before = shortHex.slice(0, bestStart).join(":");
  const after = shortHex.slice(bestStart + bestLen).join(":");
  return `${before}::${after}`;
}

// mape_calc.convert_to_data_ipv6 準拠:
//   Interface ID = 00 + IPv4(32bit) + PSID(16bit) + 00(8bit)
function convertToDataIpv6(prefixStr, targetIpv4, psidVal = 0) {
  const pfxHextets = expandIpv6Hextets(prefixStr).slice(0, 4);
  const octs = targetIpv4.trim().split(".").map((x) => parseInt(x, 10) || 0);
  while (octs.length < 4) octs.push(0);

  const psid = parseInt(psidVal, 10) || 0;
  const psidHigh = (psid >> 8) & 0xff;
  const psidLow = psid & 0xff;

  const h4 = `00${octs[0].toString(16).padStart(2, "0")}`;
  const h5 = `${octs[1].toString(16).padStart(2, "0")}${octs[2].toString(16).padStart(2, "0")}`;
  const h6 = `${octs[3].toString(16).padStart(2, "0")}${psidHigh.toString(16).padStart(2, "0")}`;
  const h7 = `${psidLow.toString(16).padStart(2, "0")}00`;

  return compressIpv6Hextets([...pfxHextets, h4, h5, h6, h7]);
}

// 動的セグメント共通の割り当て IPv4 算出 (Rule IPv4 /20 + EA-bits 上位12bit)
// vlanHextetVal は第3ヘクステットの16進数値 (例: "1021" -> 0x1021)
function calcDynamicIpv4(poolNet, vlan, vlanHextetVal, psidVal) {
  const rulePrefix = calcBmrRuleV4Prefix(poolNet, vlan);
  const octs = rulePrefix.split(".");
  const ruleV4Base = (parseInt(octs[0], 10) << 24) | (parseInt(octs[1], 10) << 16) | (parseInt(octs[2], 10) << 8);
  const eaH3 = vlanHextetVal & 0x03ff;
  const eaBits = (eaH3 << 8) | (psidVal & 0xff);
  const v4Suffix = (eaBits >> 6) & 0xfff;
  const fullV4Int = (ruleV4Base | v4Suffix) >>> 0;
  return `${(fullV4Int >>> 24) & 0xff}.${(fullV4Int >>> 16) & 0xff}.${(fullV4Int >>> 8) & 0xff}.${fullV4Int & 0xff}`;
}

function parseStaticIpv4Input(staticIp) {
  if (!staticIp) return { ipv4Prefix: "172.16.18.64", ipv4PrefixLen: 28 };
  if (staticIp.includes("/")) {
    const parts = staticIp.split("/");
    return {
      ipv4Prefix: parts[0].trim(),
      ipv4PrefixLen: parseInt(parts[1].trim(), 10) || 32,
    };
  }
  return { ipv4Prefix: staticIp, ipv4PrefixLen: 32 };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    calcPsidFromVlan,
    calcBmrRuleV4Prefix,
    ipv4ToHexHextets,
    calcBrIpv6,
    expandIpv6Hextets,
    compressIpv6Hextets,
    convertToDataIpv6,
    calcDynamicIpv4,
    parseStaticIpv4Input,
  };
}
