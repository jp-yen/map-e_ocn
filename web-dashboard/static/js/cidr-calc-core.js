// =========================================================================
// cidr-calc-core.js — IPv4 CIDR / サブネットマスク 純粋計算コアロジック
//   ブラウザ・Node.js 双方から利用可能
// =========================================================================

function ipToInt(ipStr) {
  const s = String(ipStr || "").trim();
  const m = s.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (!m) return null;
  let val = 0;
  for (let i = 1; i <= 4; i++) {
    const oct = parseInt(m[i], 10);
    if (isNaN(oct) || oct < 0 || oct > 255) return null;
    val = ((val << 8) | oct) >>> 0;
  }
  return val >>> 0;
}

function intToIp(num) {
  const n = num >>> 0;
  return [
    (n >>> 24) & 0xff,
    (n >>> 16) & 0xff,
    (n >>> 8) & 0xff,
    n & 0xff,
  ].join(".");
}

function intToBinaryOctets(num) {
  const n = num >>> 0;
  return [
    ((n >>> 24) & 0xff).toString(2).padStart(8, "0"),
    ((n >>> 16) & 0xff).toString(2).padStart(8, "0"),
    ((n >>> 8) & 0xff).toString(2).padStart(8, "0"),
    (n & 0xff).toString(2).padStart(8, "0"),
  ].join(".");
}

function prefixToMaskInt(prefix) {
  const p = Number(prefix);
  if (!Number.isInteger(p) || p < 0 || p > 32) return null;
  if (p === 0) return 0;
  return (0xffffffff << (32 - p)) >>> 0;
}

function maskIntToPrefix(maskInt) {
  const m = maskInt >>> 0;
  const inv = (~m) >>> 0;
  // 連続する 1 の後に連続する 0 になっているか検証 (inv + 1 が 2 のべき乗)
  if (((inv + 1) & inv) !== 0) return null;
  let bits = 0;
  let tmp = m;
  while (tmp & 0x80000000) {
    bits++;
    tmp = (tmp << 1) >>> 0;
  }
  return bits;
}

function parseCidrInput(rawText, fallbackPrefix = 29) {
  const s = String(rawText || "").trim();
  if (!s) {
    return { valid: false, error: "IPv4 アドレスまたは CIDR を入力してください。" };
  }

  // パターン1: a.b.c.d/len
  if (s.includes("/")) {
    const parts = s.split("/");
    if (parts.length !== 2) {
      return { valid: false, error: "CIDR 形式が不正です (例: 100.66.31.32/29)。" };
    }
    const ipInt = ipToInt(parts[0]);
    if (ipInt === null) {
      return { valid: false, error: `無効な IPv4 アドレスです: ${parts[0].trim()}` };
    }
    const pStr = parts[1].trim();
    if (!/^\d{1,2}$/.test(pStr)) {
      return { valid: false, error: `無効なプレフィックス長です: ${pStr}` };
    }
    const prefix = parseInt(pStr, 10);
    if (prefix < 0 || prefix > 32) {
      return { valid: false, error: `プレフィックス長は 0〜32 で指定してください: /${prefix}` };
    }
    return { valid: true, ip: intToIp(ipInt), ipInt, prefix, source: "cidr" };
  }

  // パターン2: a.b.c.d m.m.m.m (サブネットマスク表記)
  const spaceParts = s.split(/\s+/);
  if (spaceParts.length === 2) {
    const ipInt = ipToInt(spaceParts[0]);
    if (ipInt === null) {
      return { valid: false, error: `無効な IPv4 アドレスです: ${spaceParts[0]}` };
    }
    const maskInt = ipToInt(spaceParts[1]);
    if (maskInt === null) {
      return { valid: false, error: `無効なサブネットマスクです: ${spaceParts[1]}` };
    }
    const prefix = maskIntToPrefix(maskInt);
    if (prefix === null) {
      return { valid: false, error: `連続していないサブネットマスクです: ${spaceParts[1]}` };
    }
    return { valid: true, ip: intToIp(ipInt), ipInt, prefix, source: "mask" };
  }

  // パターン3: a.b.c.d のみ (fallbackPrefix を適用)
  const ipInt = ipToInt(s);
  if (ipInt === null) {
    return {
      valid: false,
      error: "IPv4/CIDR (例: 100.66.31.32/29) または IPv4 + マスク (例: 100.66.31.32 255.255.255.248) で入力してください。",
    };
  }
  const fb = Number(fallbackPrefix);
  const prefix = Number.isInteger(fb) && fb >= 0 && fb <= 32 ? fb : 29;
  return { valid: true, ip: intToIp(ipInt), ipInt, prefix, source: "ip" };
}

function calcCidrInfo(ipInt, prefix) {
  const ip = ipInt >>> 0;
  const maskInt = prefixToMaskInt(prefix);
  if (maskInt === null) {
    throw new RangeError(`Invalid prefix length: ${prefix}`);
  }
  const wildcardInt = (~maskInt) >>> 0;
  const networkInt = (ip & maskInt) >>> 0;
  const broadcastInt = (networkInt | wildcardInt) >>> 0;
  const totalAddresses = Math.pow(2, 32 - prefix);

  let usableHosts;
  let firstUsableInt;
  let lastUsableInt;
  let routerHostHint;

  if (prefix === 32) {
    usableHosts = 1;
    firstUsableInt = networkInt;
    lastUsableInt = networkInt;
    routerHostHint = `${intToIp(networkInt)}/32 (単一ホスト固定IP: ip address map-e / Loopback)`;
  } else if (prefix === 31) {
    usableHosts = 2;
    firstUsableInt = networkInt;
    lastUsableInt = broadcastInt;
    routerHostHint = `${intToIp(networkInt)} 〜 ${intToIp(broadcastInt)} (RFC 3021 Point-to-Point)`;
  } else {
    usableHosts = totalAddresses - 2;
    firstUsableInt = (networkInt + 1) >>> 0;
    lastUsableInt = (broadcastInt - 1) >>> 0;
    routerHostHint = `${intToIp(firstUsableInt)}/${prefix} (先頭ホスト例: GW / Loopback / unnumbered 用)`;
  }

  const network = intToIp(networkInt);
  const broadcast = intToIp(broadcastInt);
  const firstUsable = intToIp(firstUsableInt);
  const lastUsable = intToIp(lastUsableInt);
  const usableRange = prefix === 32 ? firstUsable : `${firstUsable} 〜 ${lastUsable}`;

  return {
    inputIp: intToIp(ip),
    prefix,
    canonicalCidr: `${network}/${prefix}`,
    isCanonical: ip === networkInt,
    network,
    networkInt,
    broadcast,
    broadcastInt,
    subnetMask: intToIp(maskInt),
    wildcardMask: intToIp(wildcardInt),
    totalAddresses,
    usableHosts,
    firstUsable,
    lastUsable,
    usableRange,
    routerHostHint,
    ipBinary: intToBinaryOctets(ip),
    maskBinary: intToBinaryOctets(maskInt),
    networkBinary: intToBinaryOctets(networkInt),
  };
}

function getAdjacentBlocks(networkInt, prefix) {
  const maskInt = prefixToMaskInt(prefix);
  if (maskInt === null) return { prev: null, current: null, next: null };
  const aligned = (networkInt & maskInt) >>> 0;
  const blockSize = Math.pow(2, 32 - prefix);

  const prev = aligned >= blockSize
    ? calcCidrInfo((aligned - blockSize) >>> 0, prefix)
    : null;
  const current = calcCidrInfo(aligned, prefix);
  const nextStart = aligned + blockSize;
  const next = nextStart <= 0xffffffff
    ? calcCidrInfo(nextStart >>> 0, prefix)
    : null;

  return { prev, current, next };
}

function splitSubnet(networkInt, prefix, targetPrefix, limit = 64) {
  const p = Number(prefix);
  const tp = Number(targetPrefix);
  const maskInt = prefixToMaskInt(p);
  if (maskInt === null || !Number.isInteger(tp) || tp < p || tp > 32) {
    return { blocks: [], totalBlocks: 0, truncated: false };
  }
  const aligned = (networkInt & maskInt) >>> 0;
  const totalBlocks = Math.pow(2, tp - p);
  const childSize = Math.pow(2, 32 - tp);
  const count = Math.min(totalBlocks, limit);
  const blocks = [];

  for (let i = 0; i < count; i++) {
    const start = (aligned + i * childSize) >>> 0;
    const info = calcCidrInfo(start, tp);
    blocks.push({
      cidr: info.canonicalCidr,
      network: info.network,
      networkInt: info.networkInt,
      prefix: tp,
      firstUsable: info.firstUsable,
      lastUsable: info.lastUsable,
      broadcast: info.broadcast,
      usableHosts: info.usableHosts,
      usableRange: info.usableRange,
    });
  }

  return {
    blocks,
    totalBlocks,
    truncated: totalBlocks > count,
  };
}

function cidrsOverlap(netA, prefixA, netB, prefixB) {
  const maskA = prefixToMaskInt(prefixA);
  const maskB = prefixToMaskInt(prefixB);
  if (maskA === null || maskB === null) return false;
  const startA = (netA & maskA) >>> 0;
  const endA = (startA | ((~maskA) >>> 0)) >>> 0;
  const startB = (netB & maskB) >>> 0;
  const endB = (startB | ((~maskB) >>> 0)) >>> 0;
  return startA <= endB && startB <= endA;
}

function getCidrQuickRefTable() {
  const prefixes = [32, 31, 30, 29, 28, 27, 26, 25, 24, 23, 22, 20, 16];
  return prefixes.map((p) => {
    const maskInt = prefixToMaskInt(p);
    const total = Math.pow(2, 32 - p);
    const usable = p === 32 ? 1 : (p === 31 ? 2 : total - 2);
    return {
      prefix: p,
      subnetMask: intToIp(maskInt),
      totalAddresses: total,
      usableHosts: usable,
    };
  });
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    ipToInt,
    intToIp,
    intToBinaryOctets,
    prefixToMaskInt,
    maskIntToPrefix,
    parseCidrInput,
    calcCidrInfo,
    getAdjacentBlocks,
    splitSubnet,
    cidrsOverlap,
    getCidrQuickRefTable,
  };
}
