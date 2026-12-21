import { formatTime, getDatePartsInTz } from "./time";

function normalizeNameList(rawSet) {
  return Array.from(rawSet)
    .map((s) => String(s || "").trim())
    .filter(Boolean)
    .sort((a, b) => b.length - a.length);
}

function addMemberNames(targetSet, member) {
  if (!member) return;
  for (const val of [member.display_name, member.sender_id, member.id]) {
    const s = String(val || "").trim();
    if (s) targetSet.add(s);
  }
  if (Array.isArray(member.aliases)) {
    for (const a of member.aliases) {
      const s = String(typeof a === "string" ? a : a?.name || "").trim();
      if (s) targetSet.add(s);
    }
  }
}

/**
 * 收集双人各自的全部已知标识（当前昵称、历史曾用名、QQ 号），按长度降序排列。
 */
export function collectMemberIdentities(memberA, memberB, items = []) {
  const setA = new Set();
  const setB = new Set();
  addMemberNames(setA, memberA);
  addMemberNames(setB, memberB);

  const idA = String(memberA?.id || memberA?.sender_id || "").trim();
  const idB = String(memberB?.id || memberB?.sender_id || "").trim();

  for (const item of items || []) {
    const fromId = String(item.from_id || "").trim();
    const toId = String(item.to_id || "").trim();
    const fromName = String(item.from_name || "").trim();
    const toName = String(item.to_name || "").trim();

    if (item.direction === "a_to_b" || (idA && fromId === idA)) {
      if (fromName) setA.add(fromName);
      if (fromId) setA.add(fromId);
      if (toName) setB.add(toName);
      if (toId) setB.add(toId);
    } else if (item.direction === "b_to_a" || (idB && fromId === idB)) {
      if (fromName) setB.add(fromName);
      if (fromId) setB.add(fromId);
      if (toName) setA.add(toName);
      if (toId) setA.add(toId);
    }
  }

  const all = new Set([...setA, ...setB]);
  return {
    namesA: normalizeNameList(setA),
    namesB: normalizeNameList(setB),
    allNames: normalizeNameList(all),
  };
}

const MENTION_PREFIX_RE = /^[\s\u2005\u200b\u3000]*[@＠]/;
const MENTION_TRAIL_RE = /^[\s\u2005\u200b\u3000]*[:：]?[\s\u2005\u200b\u3000]*/;
const ASCII_WORD_RE = /^[A-Za-z0-9_]$/;

/**
 * 仅在展示层剥离正文开头的 `@对方昵称` / `@曾用名` / `@QQ号`（含后跟空白与常见 QQ 四分之一空格 \u2005）。
 * 若剥离后为空则回退保留原文本，不出现空白气泡。
 */
export function stripLeadingMention(text, candidateNames = []) {
  const original = String(text ?? "");
  const trimmedOrig = original.trim();
  if (!trimmedOrig || !candidateNames.length) return trimmedOrig;

  let cur = trimmedOrig;
  let strippedAny = false;

  for (let guard = 0; guard < 4; guard++) {
    const prefixMatch = cur.match(MENTION_PREFIX_RE);
    if (!prefixMatch) break;
    const afterAt = cur.slice(prefixMatch[0].length);
    const afterAtLower = afterAt.toLowerCase();

    let matchedLen = 0;
    for (const name of candidateNames) {
      if (!name || afterAt.length < name.length) continue;
      if (afterAtLower.startsWith(name.toLowerCase())) {
        const nextChar = afterAt.charAt(name.length);
        const endsWithAsciiWord = ASCII_WORD_RE.test(name.charAt(name.length - 1));
        if (endsWithAsciiWord && nextChar && ASCII_WORD_RE.test(nextChar)) {
          continue;
        }
        matchedLen = name.length;
        break;
      }
    }

    if (!matchedLen) break;
    const rest = afterAt.slice(matchedLen).replace(MENTION_TRAIL_RE, "");
    cur = rest;
    strippedAny = true;
    if (!cur) break;
  }

  if (!strippedAny) return trimmedOrig;
  return cur.trim() || trimmedOrig;
}

/**
 * 净化引用预览条：去除开头的 `对方昵称：` 及前导 `@...`，压缩换行为单行干货。
 */
export function cleanQuotedPreview(item, allCandidateNames = []) {
  const raw = String(item?.target_content || item?.reply_preview || "").trim();
  if (!raw) return "";

  let cur = raw;
  // 若文本以「已知昵称：」或「已知昵称: 」开头，先剥离冗余署名
  const lower = cur.toLowerCase();
  for (const name of allCandidateNames) {
    if (!name || cur.length <= name.length) continue;
    if (lower.startsWith(name.toLowerCase())) {
      const rest = cur.slice(name.length);
      const colonMatch = rest.match(/^[\s\u2005\u3000]*[:：][\s\u2005\u3000]*/);
      if (colonMatch) {
        cur = rest.slice(colonMatch[0].length).trim();
        break;
      }
    }
  }

  cur = stripLeadingMention(cur, allCandidateNames);
  const singleLine = cur.replace(/\s*\n+\s*/g, " ").trim();
  return singleLine || raw.replace(/\s*\n+\s*/g, " ").trim();
}

function isDirectReplyTo(curr, prev) {
  if (!curr || !prev) return false;
  if (curr.target_row_id && prev.id && Number(curr.target_row_id) === Number(prev.id)) {
    return true;
  }
  if (curr.reply_to_id && prev.message_id && String(curr.reply_to_id) === String(prev.message_id)) {
    return true;
  }
  return false;
}

function dayKeyInTz(ts, tz) {
  const p = getDatePartsInTz(ts, tz);
  return `${p.year}-${p.month}-${p.day}`;
}

/**
 * 构建双边对话气泡流：
 * - 左/右分边（memberA 靠左，memberB 靠右）
 * - 展示层去噪（正文剥离前导 @对方，引用条去冗余署名与 @）
 * - 连续接话去复读（全部视图正序且回复紧邻上一条、间隔 <= 10 分钟时隐藏引用框）
 * - 微信式时间分割线（间隔 > 5 分钟或跨天插入居中时间标签）
 */
export function buildPairTimeline(
  items,
  {
    memberA = null,
    memberB = null,
    directionFilter = "all",
    keyword = "",
    order = "asc",
    timeZone = "Asia/Shanghai",
  } = {}
) {
  const { namesA, namesB, allNames } = collectMemberIdentities(memberA, memberB, items);
  const kw = String(keyword || "").trim().toLowerCase();

  const prepared = [];
  for (const item of items || []) {
    if (directionFilter !== "all" && item.direction !== directionFilter) continue;
    const side = item.direction === "b_to_a" ? "right" : "left";
    const targetNames = side === "left" ? namesB : namesA;
    const displayContent = stripLeadingMention(item.content, targetNames);
    const displayQuote = cleanQuotedPreview(item, allNames);

    if (kw) {
      const hay = `${item.from_name}\n${item.to_name}\n${item.content}\n${displayContent}\n${item.target_content || ""}\n${displayQuote}`.toLowerCase();
      if (!hay.includes(kw)) continue;
    }

    prepared.push({
      item,
      side,
      displayContent,
      displayQuote,
    });
  }

  const canDedupeQuote = directionFilter === "all" && !kw && order === "asc";
  const result = [];
  let prevItem = null;
  let prevDay = "";

  for (let i = 0; i < prepared.length; i++) {
    const entry = prepared[i];
    const curr = entry.item;
    const currDay = dayKeyInTz(curr.timestamp, timeZone);
    const gap = prevItem ? Math.abs(Number(curr.timestamp || 0) - Number(prevItem.timestamp || 0)) : Infinity;
    const showTimeDivider = i === 0 || gap > 300 || currDay !== prevDay;

    const isAdjacentContinuous =
      canDedupeQuote && prevItem && isDirectReplyTo(curr, prevItem) && gap <= 600;
    const showQuote = Boolean(entry.displayQuote) && !isAdjacentContinuous;

    result.push({
      ...entry,
      showTimeDivider,
      timeDividerLabel: showTimeDivider ? formatTime(curr.timestamp, timeZone) : "",
      showQuote,
    });

    prevItem = curr;
    prevDay = currDay;
  }

  return result;
}
