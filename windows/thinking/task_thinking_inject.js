/*
 * Task mode thinking levels for the Gemini desktop app on Windows.
 * SPDX-License-Identifier: GPL-3.0-or-later (see LICENSE in this folder)
 *
 * Adapted from the "taskThinking" plugin of GG++, https://github.com/0-V-linuxdo/GGPP
 * (sites/gemini/plugins/taskThinking, at commit cae37ee9cbf438557cb8a9f8d3ff05cb3ef101bf).
 * Changed on 2026-12-29: one plain script for the desktop app, a fixed default level, the policy answer is
 * unlocked as it arrives, and it writes to the app's own log.
 */
(() => {
  const STATE_KEY = "__geminiWinTaskThinking";
  if (window[STATE_KEY] && window[STATE_KEY].installed) return;

  const DEFAULT_LEVEL_NAME = "__DEFAULT_LEVEL__";
  const LEVEL_NAME_TO_NUM = { low: 1, medium: 4, high: 2 };
  const LEVEL_NUM_TO_ENUM = {
    1: "THINKING_LEVEL_STANDARD",
    2: "THINKING_LEVEL_EXTENDED",
    3: "THINKING_LEVEL_DEEP_THINK",
    4: "THINKING_LEVEL_MEDIUM",
  };
  const TARGET_NUM = LEVEL_NAME_TO_NUM[DEFAULT_LEVEL_NAME] || 2;
  const TARGET_ENUM = LEVEL_NUM_TO_ENUM[TARGET_NUM] || "THINKING_LEVEL_EXTENDED";

  const state = {
    installed: true,
    version: "1.0.0",
    defaultLevel: DEFAULT_LEVEL_NAME,
    otAQ7bPatchedCount: 0,
    otAQ7bUnlockedModels: 0,
    relayPatchedConfigs: 0,
    relayActive: false,
    angularDefaultApplied: 0,
    bridgePatchedCount: 0,
    lastError: null,
  };
  try {
    Object.defineProperty(window, STATE_KEY, {
      value: state,
      configurable: true,
      writable: false,
      enumerable: false,
    });
  } catch {
    window[STATE_KEY] = state;
  }

  function emitLog(level, message) {
    try {
      const text = String(message || "");
      if (window.geminiNative && typeof window.geminiNative.log === "function") {
        window.geminiNative.log(level, "task_thinking", text);
      }
      if (level === "warn" || level === "error") {
        console.warn("[task_thinking]", text);
      } else {
        console.info("[task_thinking]", text);
      }
    } catch {}
  }

  function isOtAQ7bRequest(rawUrl, bodyText) {
    if (typeof rawUrl === "string" && rawUrl) {
      try {
        const base = typeof location !== "undefined" && location.href ? location.href : "https://gemini.google.com";
        const parsed = new URL(rawUrl, base);
        if (/\/_\/BardChatUi\/data\/batchexecute\/?$/.test(parsed.pathname)) {
          const rpcids = parsed.searchParams.get("rpcids");
          if (rpcids && rpcids.split(",").some((id) => id.trim() === "otAQ7b")) {
            return true;
          }
          if (typeof bodyText === "string" && bodyText.includes("otAQ7b")) {
            return true;
          }
        }
      } catch {}
    }
    return false;
  }

  function patchOtAQ7bPayload(payload) {
    if (!Array.isArray(payload) || !Array.isArray(payload[24]) || !Array.isArray(payload[24][1])) {
      return { changed: false, unlocked: 0, models: [] };
    }
    const entries = payload[24][1];
    const chatByKey = new Map();
    const chatByMode = new Map();

    for (const entry of entries) {
      if (!Array.isArray(entry)) continue;
      const header = entry[0];
      const levels = entry[1];
      const surfaces = entry[3];
      if (!Array.isArray(header) || !Array.isArray(surfaces) || !surfaces.includes(1)) continue;
      const mode = header[1];
      if (typeof mode !== "number" || mode <= 0 || header[14]) continue;
      if (!Array.isArray(levels) || levels.length <= 1) continue;
      const variant = typeof header[3] === "string" ? header[3] : "";
      const policy = {
        levels,
        style: header[15],
        title: header[16],
      };
      chatByKey.set(`${mode}:${variant}`, policy);
      if (!chatByMode.has(mode)) {
        chatByMode.set(mode, policy);
      }
    }

    let unlocked = 0;
    const models = [];
    for (const entry of entries) {
      if (!Array.isArray(entry)) continue;
      const header = entry[0];
      const surfaces = entry[3];
      if (!Array.isArray(header) || !Array.isArray(surfaces)) continue;
      if (!surfaces.includes(2) || surfaces.includes(1)) continue;
      const mode = header[1];
      if (typeof mode !== "number" || mode <= 0 || header[14]) continue;
      const variant = typeof header[3] === "string" ? header[3] : "";
      const chat = chatByKey.get(`${mode}:${variant}`) || chatByMode.get(mode);
      if (!chat) continue;
      if (Array.isArray(entry[1]) && entry[1].length >= chat.levels.length) continue;

      entry[1] = JSON.parse(JSON.stringify(chat.levels));
      if (typeof entry[2] === "number" && entry[2] === 1 && chat.levels.some((opt) => Array.isArray(opt) && opt[0] === TARGET_NUM)) {
        entry[2] = TARGET_NUM;
      }
      if (chat.style !== undefined && chat.style !== null) {
        while (header.length < 16) header.push(null);
        header[15] = chat.style;
      }
      if (typeof chat.title === "string" && chat.title) {
        while (header.length < 17) header.push(null);
        header[16] = chat.title;
      }
      unlocked += 1;
      models.push(String(header[12] || header[4] || mode));
    }

    return { changed: unlocked > 0, unlocked, models };
  }

  function patchFrames(frames) {
    let changed = false;
    let unlocked = 0;
    const models = [];
    if (!Array.isArray(frames)) return { changed, unlocked, models };
    for (const frame of frames) {
      if (!Array.isArray(frame) || frame[0] !== "wrb.fr" || frame[1] !== "otAQ7b" || typeof frame[2] !== "string") {
        continue;
      }
      let payload;
      try {
        payload = JSON.parse(frame[2]);
      } catch {
        continue;
      }
      const res = patchOtAQ7bPayload(payload);
      if (res.changed) {
        frame[2] = JSON.stringify(payload);
        changed = true;
        unlocked += res.unlocked;
        models.push(...res.models);
      }
    }
    return { changed, unlocked, models };
  }

  function patchBatchExecuteText(text) {
    if (typeof text !== "string" || !text || !text.includes("otAQ7b")) {
      return { changed: false, unlocked: 0, models: [] };
    }
    const prefixMatch = /^\)\]\}'\r?\n\r?\n|^\)\]\}'\r?\n/.exec(text);
    const prefix = prefixMatch ? prefixMatch[0] : "";
    const rest = prefix ? text.slice(prefix.length) : text;
    const trimmedLead = rest.trimStart();
    if (!trimmedLead) return { changed: false, unlocked: 0, models: [] };

    if (trimmedLead.startsWith("[")) {
      try {
        const lead = /^\s*/.exec(rest)[0];
        const trail = /\s*$/.exec(rest)[0];
        const frames = JSON.parse(rest);
        const res = patchFrames(frames);
        if (!res.changed) return { changed: false, unlocked: 0, models: [] };
        return {
          changed: true,
          text: prefix + lead + JSON.stringify(frames) + trail,
          unlocked: res.unlocked,
          models: res.models,
        };
      } catch {
        return { changed: false, unlocked: 0, models: [] };
      }
    }

    let pos = 0;
    let anyChanged = false;
    let totalUnlocked = 0;
    const allModels = [];
    const outParts = [];

    while (pos < rest.length) {
      const chunkStart = pos;
      const nl = rest.indexOf("\n", pos);
      if (nl === -1 || nl === pos) {
        if (rest.slice(pos).trim() === "") {
          outParts.push(rest.slice(pos));
          break;
        }
        return { changed: false, unlocked: 0, models: [] };
      }
      const lenRaw = rest.slice(pos, nl).trim();
      if (!/^\d+$/.test(lenRaw)) return { changed: false, unlocked: 0, models: [] };
      const len = Number(lenRaw);
      if (!Number.isInteger(len) || len <= 0 || nl + len > rest.length) {
        return { changed: false, unlocked: 0, models: [] };
      }
      const chunk = rest.slice(nl, nl + len);
      pos = nl + len;

      let frames = null;
      try {
        frames = JSON.parse(chunk);
      } catch {
        outParts.push(rest.slice(chunkStart, pos));
        continue;
      }

      const res = patchFrames(frames);
      if (res.changed) {
        const lead = /^\s*/.exec(chunk)[0];
        const trail = /\s*$/.exec(chunk)[0];
        const newChunk = lead + JSON.stringify(frames) + trail;
        outParts.push(String(newChunk.length) + newChunk);
        anyChanged = true;
        totalUnlocked += res.unlocked;
        allModels.push(...res.models);
      } else {
        outParts.push(rest.slice(chunkStart, pos));
      }
    }

    if (!anyChanged) return { changed: false, unlocked: 0, models: [] };
    return {
      changed: true,
      text: prefix + outParts.join(""),
      unlocked: totalUnlocked,
      models: allModels,
    };
  }

  function installFetchAndXhrOtAQ7bHooks() {
    const origFetch = window.fetch;
    if (typeof origFetch === "function") {
      window.fetch = async function patchedFetch(input, init) {
        const reqUrl =
          typeof input === "string"
            ? input
            : input && typeof input.href === "string"
              ? input.href
              : input && typeof input.url === "string"
                ? input.url
                : "";
        const bodyText = typeof init?.body === "string" ? init.body : "";
        const resp = await origFetch.call(this, input, init);
        try {
          const respUrl = resp && typeof resp.url === "string" ? resp.url : "";
          if (!resp || !resp.ok || (!isOtAQ7bRequest(reqUrl, bodyText) && !isOtAQ7bRequest(respUrl, bodyText))) {
            return resp;
          }
          const rawText = await resp.clone().text();
          const patched = patchBatchExecuteText(rawText);
          if (!patched.changed) return resp;
          const headers = new Headers(resp.headers);
          headers.delete("content-length");
          headers.delete("content-encoding");
          const nextResp = new Response(patched.text, {
            status: resp.status,
            statusText: resp.statusText,
            headers,
          });
          if (respUrl) {
            try {
              Object.defineProperty(nextResp, "url", { value: respUrl });
            } catch {}
          }
          state.otAQ7bPatchedCount += 1;
          state.otAQ7bUnlockedModels = patched.unlocked;
          emitLog("info", `otAQ7b fetch unlocked ${patched.unlocked} task model(s): ${patched.models.join(", ")}`);
          return nextResp;
        } catch (err) {
          state.lastError = String(err?.message || err);
          emitLog("warn", `otAQ7b fetch patch failed: ${state.lastError}`);
          return resp;
        }
      };
    }

    const XhrProto = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
    if (XhrProto) {
      const origOpen = XhrProto.open;
      const origSend = XhrProto.send;
      const respTextDesc = Object.getOwnPropertyDescriptor(XhrProto, "responseText");
      const respDesc = Object.getOwnPropertyDescriptor(XhrProto, "response");

      XhrProto.open = function patchedOpen(method, url, ...rest) {
        this.__ttUrl = typeof url === "string" ? url : String(url || "");
        return origOpen.call(this, method, url, ...rest);
      };

      XhrProto.send = function patchedSend(body) {
        const url = this.__ttUrl || "";
        const bodyText = typeof body === "string" ? body : "";
        if (isOtAQ7bRequest(url, bodyText) && respTextDesc && respTextDesc.get) {
          const xhr = this;
          let cachedPatched = null;
          const readPatchedText = () => {
            if (cachedPatched !== null) return cachedPatched;
            const raw = respTextDesc.get.call(xhr);
            if (xhr.readyState === 4 && typeof raw === "string" && raw.length > 0) {
              const patched = patchBatchExecuteText(raw);
              if (patched.changed) {
                cachedPatched = patched.text;
                state.otAQ7bPatchedCount += 1;
                state.otAQ7bUnlockedModels = patched.unlocked;
                emitLog("info", `otAQ7b xhr unlocked ${patched.unlocked} task model(s): ${patched.models.join(", ")}`);
                return cachedPatched;
              }
              cachedPatched = raw;
            }
            return raw;
          };
          Object.defineProperty(xhr, "responseText", {
            configurable: true,
            get: readPatchedText,
          });
          if (respDesc && respDesc.get) {
            Object.defineProperty(xhr, "response", {
              configurable: true,
              get() {
                if (xhr.responseType === "" || xhr.responseType === "text") {
                  return readPatchedText();
                }
                return respDesc.get.call(xhr);
              },
            });
          }
        }
        return origSend.call(this, body);
      };
    }
  }

  const RELAY_VIEWER_STATUS_ID = "client:root:viewer:status";
  const RELAY_MODE_POLICY_ID = "client:root:viewer:status:geminiModePolicy";
  const RELAY_AVAILABLE_MODELS_ID = "client:root:viewer:status:$r:availableModels";
  const relayPatchedSources = new WeakMap();
  let cachedRelayEnv = null;

  function readIndexedStrings(arrLike) {
    const out = [];
    const len = typeof arrLike?.length === "number" ? arrLike.length : 0;
    for (let i = 0; i < len; i++) {
      if (typeof arrLike[i] === "string") out.push(arrLike[i]);
    }
    return out;
  }

  function isLiveRelayEnv(candidate) {
    try {
      return Boolean(
        candidate &&
          typeof candidate.getStore === "function" &&
          typeof candidate.commitUpdate === "function" &&
          candidate.getStore()?.getSource?.(),
      );
    } catch {
      return false;
    }
  }

  function findRelayEnvFromDom() {
    const anchors = [
      document.querySelector("[data-test-id='bard-mode-menu-button'], [data-testid='bard-mode-menu-button']"),
      document.querySelector("[data-chat-composer-dock]"),
      document.querySelector("[data-chat-island-root]"),
      document.querySelector("[data-test-id='chat-container'], [data-testid='chat-container']"),
    ];
    for (const anchor of anchors) {
      if (!anchor) continue;
      let fiber = null;
      try {
        for (const key of Object.keys(anchor)) {
          if (key.startsWith("__reactFiber$") || key.startsWith("__reactInternalInstance$")) {
            fiber = anchor[key];
            break;
          }
        }
      } catch {
        continue;
      }
      let cur = fiber;
      let depth = 0;
      while (cur && depth < 320) {
        const mp = cur.memoizedProps;
        if (mp && typeof mp === "object") {
          const candidates = [
            mp.queryRef?.environment,
            mp.initialQueryRef?.environment,
            mp.environment,
            mp.relayEnvironment,
            mp.value?.environment,
            mp.value,
          ];
          for (const c of candidates) {
            if (isLiveRelayEnv(c)) return c;
          }
        }
        cur = cur.return;
        depth += 1;
      }
    }
    return null;
  }

  function isModeLocked(source, modeRec) {
    if (!modeRec || typeof modeRec !== "object") return true;
    if (modeRec.isDisabled === true) return true;
    const upsellRef = modeRec.upsellConfig?.__ref;
    if (typeof upsellRef === "string" && upsellRef) {
      const rec = source.get(upsellRef);
      if (rec && rec._isPresent !== false) return true;
    } else if (modeRec.upsellConfig && typeof modeRec.upsellConfig === "object") {
      return true;
    }
    return false;
  }

  function isAutoCategory(cat) {
    return cat === "MODE_CATEGORY_AUTO" || cat === "MODE_CATEGORY_FLASH_LITE" || cat === "MODE_CATEGORY_UNSPECIFIED";
  }

  function buildLocalizedLevels(serverTitle) {
    const rawLang = (document.documentElement?.lang || navigator.language || "en").toLowerCase();
    if (rawLang.includes("hant") || rawLang.startsWith("zh-tw") || rawLang.startsWith("zh-hk") || serverTitle === "思考程度") {
      return {
        headerTitle: serverTitle || "思考程度",
        levels: [
          { thinkingLevel: "THINKING_LEVEL_STANDARD", title: "低", description: "適合快速處理日常任務" },
          { thinkingLevel: "THINKING_LEVEL_MEDIUM", title: "中", description: "平衡思考深度與回應速度" },
          { thinkingLevel: "THINKING_LEVEL_EXTENDED", title: "高", description: "深入推理複雜多步驟任務" },
        ],
      };
    }
    if (rawLang.startsWith("zh")) {
      return {
        headerTitle: serverTitle || "思考程度",
        levels: [
          { thinkingLevel: "THINKING_LEVEL_STANDARD", title: "低", description: "适合快速处理日常任务" },
          { thinkingLevel: "THINKING_LEVEL_MEDIUM", title: "中", description: "平衡思考深度与响应速度" },
          { thinkingLevel: "THINKING_LEVEL_EXTENDED", title: "高", description: "深入推理复杂多步骤任务" },
        ],
      };
    }
    return {
      headerTitle: serverTitle || "Thinking level",
      levels: [
        { thinkingLevel: "THINKING_LEVEL_STANDARD", title: "Low", description: "Faster responses for everyday tasks" },
        { thinkingLevel: "THINKING_LEVEL_MEDIUM", title: "Medium", description: "Balanced reasoning and speed" },
        { thinkingLevel: "THINKING_LEVEL_EXTENDED", title: "High", description: "Deeper reasoning for complex tasks" },
      ],
    };
  }

  function syncRelaySubmenu(forceDomScan) {
    let env = !forceDomScan && isLiveRelayEnv(cachedRelayEnv) ? cachedRelayEnv : null;
    if (!env) {
      env = findRelayEnvFromDom() || (isLiveRelayEnv(cachedRelayEnv) ? cachedRelayEnv : null);
    }
    if (!env) return false;
    cachedRelayEnv = env;

    let source;
    try {
      source = env.getStore()?.getSource?.();
    } catch {
      return false;
    }
    if (!source || typeof source.get !== "function") return false;

    const policyRec =
      source.get(RELAY_MODE_POLICY_ID) ||
      (source.get(RELAY_VIEWER_STATUS_ID)?.geminiModePolicy?.__ref
        ? source.get(source.get(RELAY_VIEWER_STATUS_ID).geminiModePolicy.__ref)
        : null);
    if (!policyRec || typeof policyRec !== "object") return false;

    const cfgIds = readIndexedStrings(policyRec.configs?.__refs);
    if (cfgIds.length === 0) return false;

    let serverHeaderTitle = "";
    let templateTlId = "";
    const chatMultiByKey = new Map();
    const remyCandidates = [];

    for (const cfgId of cfgIds) {
      const cfgRec = source.get(cfgId);
      if (!cfgRec || typeof cfgRec !== "object") continue;
      const mcId = typeof cfgRec.modeConfig?.__ref === "string" ? cfgRec.modeConfig.__ref : "";
      const mcRec = mcId ? source.get(mcId) : null;
      if (!mcRec || typeof mcRec !== "object") continue;

      if (!serverHeaderTitle && typeof mcRec.thinkingLevelMenuHeaderTitle === "string" && mcRec.thinkingLevelMenuHeaderTitle.trim()) {
        serverHeaderTitle = mcRec.thinkingLevelMenuHeaderTitle.trim();
      }

      const tlIds = readIndexedStrings(cfgRec.thinkingLevelConfigs?.__refs);
      for (const tid of tlIds) {
        if (!templateTlId && source.get(tid)) templateTlId = tid;
      }

      const hosts = readIndexedStrings(cfgRec.hosts);
      const cat = typeof mcRec.modeCategory === "string" ? mcRec.modeCategory.trim() : "";
      const variant = typeof mcRec.modeVariantId === "string" ? mcRec.modeVariantId.trim() : "";
      const rawModelId = typeof mcRec.id === "string" ? mcRec.id.trim() : "";
      const variantKey = `${cat}::${variant}`;
      const modelIdKey = rawModelId ? `id::${rawModelId}` : "";

      if (hosts.includes("MODE_PICKER_HOST_CHAT")) {
        const unlocked = tlIds.filter((tid) => {
          const r = source.get(tid);
          return r && r.isDisabled !== true && typeof r.thinkingLevel === "string";
        });
        if (unlocked.length >= 2) {
          chatMultiByKey.set(variantKey, unlocked);
          if (modelIdKey) chatMultiByKey.set(modelIdKey, unlocked);
        }
      }

      if (hosts.includes("MODE_PICKER_HOST_REMY")) {
        if (!cat || isAutoCategory(cat) || isModeLocked(source, mcRec)) continue;
        let primaryBtn = "";
        for (const tid of tlIds) {
          const tr = source.get(tid);
          if (typeof tr?.desktopWebPickerButtonPrimaryText === "string" && tr.desktopWebPickerButtonPrimaryText.trim()) {
            primaryBtn = tr.desktopWebPickerButtonPrimaryText.trim();
            break;
          }
        }
        if (!primaryBtn) {
          primaryBtn =
            (typeof mcRec.title === "string" && mcRec.title.trim()) ||
            (typeof mcRec.description === "string" && mcRec.description.trim()) ||
            "Gemini";
        }
        remyCandidates.push({
          cfgId,
          mcId,
          cat,
          variantKey,
          modelIdKey,
          primaryBtn,
          alreadyExpandable: mcRec.thinkingLevelMenuDisplayStyle === "THINKING_LEVEL_MENU_DISPLAY_STYLE_EXPANDABLE",
          currentImplicit: cfgRec.implicitThinkingLevel,
          currentTlIds: tlIds,
        });
      }
    }

    if (remyCandidates.length === 0) return false;

    const sig = `${TARGET_ENUM}|${cfgIds.join(",")}`;
    const prevSig = relayPatchedSources.get(source);
    if (
      prevSig === sig &&
      remyCandidates.every(
        (c) => c.alreadyExpandable && c.currentTlIds.length >= 2 && c.currentImplicit === TARGET_ENUM,
      )
    ) {
      state.relayActive = true;
      return true;
    }

    const preset = buildLocalizedLevels(serverHeaderTitle);
    let patchedCount = 0;
    const patchedCats = [];

    try {
      env.commitUpdate((storeProxy) => {
        const templateProxy = templateTlId ? storeProxy.get(templateTlId) : null;
        for (const cand of remyCandidates) {
          const cfgProxy = storeProxy.get(cand.cfgId);
          const mcProxy = storeProxy.get(cand.mcId);
          if (!cfgProxy || !mcProxy) continue;

          mcProxy.setValue("THINKING_LEVEL_MENU_DISPLAY_STYLE_EXPANDABLE", "thinkingLevelMenuDisplayStyle");
          mcProxy.setValue(preset.headerTitle, "thinkingLevelMenuHeaderTitle");

          const chatSourceIds =
            (cand.modelIdKey ? chatMultiByKey.get(cand.modelIdKey) : undefined) ||
            chatMultiByKey.get(cand.variantKey);

          const nextProxies = [];
          const available = [];

          if (chatSourceIds && chatSourceIds.length >= 2) {
            for (let idx = 0; idx < chatSourceIds.length; idx++) {
              const chatTl = storeProxy.get(chatSourceIds[idx]);
              if (!chatTl) continue;
              const synthId = `${cand.cfgId}:thinkingLevelConfigs:win_tt_chat_${idx}`;
              const rec = storeProxy.get(synthId) || storeProxy.create(synthId, "assistant_lamda_ClientThinkingLevelConfig");
              if (templateProxy && typeof rec.copyFieldsFrom === "function") rec.copyFieldsFrom(templateProxy);
              if (typeof rec.copyFieldsFrom === "function") rec.copyFieldsFrom(chatTl);
              const lvl = String(chatTl.getValue("thinkingLevel") || "THINKING_LEVEL_STANDARD");
              const title = String(chatTl.getValue("title") || "");
              rec.setValue(lvl, "thinkingLevel");
              rec.setValue(title, "title");
              rec.setValue(false, "isDisabled");
              nextProxies.push(rec);
              available.push(lvl);
            }
          } else {
            const localTplId = cand.currentTlIds[0] || templateTlId;
            const localTpl = localTplId ? storeProxy.get(localTplId) : templateProxy;
            for (const item of preset.levels) {
              const synthId = `${cand.cfgId}:thinkingLevelConfigs:win_tt_${item.thinkingLevel}`;
              const rec = storeProxy.get(synthId) || storeProxy.create(synthId, "assistant_lamda_ClientThinkingLevelConfig");
              if (localTpl && typeof rec.copyFieldsFrom === "function") rec.copyFieldsFrom(localTpl);
              rec.setValue(item.thinkingLevel, "thinkingLevel");
              rec.setValue(item.title, "title");
              rec.setValue(item.description, "description");
              rec.setValue(false, "isDisabled");
              rec.setValue("Gemini", "pickerButtonPrimaryText");
              rec.setValue(cand.primaryBtn, "pickerButtonSecondaryText");
              rec.setValue(cand.primaryBtn, "desktopWebPickerButtonPrimaryText");
              rec.setValue(item.title, "desktopWebPickerButtonSecondaryText");
              rec.setValue([], "disabledFeatureGates");
              rec.setValue(null, "routingVariantId");
              nextProxies.push(rec);
              available.push(item.thinkingLevel);
            }
          }

          if (nextProxies.length >= 2) {
            cfgProxy.setLinkedRecords(nextProxies, "thinkingLevelConfigs");
            const nextImplicit = available.includes(TARGET_ENUM)
              ? TARGET_ENUM
              : available[available.length - 1];
            cfgProxy.setValue(nextImplicit, "implicitThinkingLevel");
            patchedCount += 1;
            patchedCats.push(cand.cat);
          }
        }

        const amProxy = storeProxy.get(RELAY_AVAILABLE_MODELS_ID);
        if (amProxy) {
          amProxy.setValue(true, "__resolverValueMayBeInvalid");
        }
      });

      if (patchedCount > 0) {
        relayPatchedSources.set(source, sig);
        state.relayPatchedConfigs = patchedCount;
        state.relayActive = true;
        emitLog("info", `relay unlocked ${patchedCount} task config(s) default=${TARGET_ENUM}: ${patchedCats.join(", ")}`);
        return true;
      }
    } catch (err) {
      state.lastError = String(err?.message || err);
      emitLog("warn", `relay submenu patch failed: ${state.lastError}`);
    }
    return false;
  }

  const wrappedBridges = new WeakSet();
  function ensureBardWebBridgeHook() {
    try {
      const bbx = window["__bbxboq-bard-web"];
      const apiBridge = bbx && bbx.googleApiBridge;
      if (!apiBridge || typeof apiBridge !== "object" || wrappedBridges.has(apiBridge)) {
        return Boolean(apiBridge && wrappedBridges.has(apiBridge));
      }
      wrappedBridges.add(apiBridge);
      for (const methodName of ["getBardBidiSessionMetadata", "getBardApplicationMetadataHeader"]) {
        const origFn = apiBridge[methodName];
        if (typeof origFn !== "function") continue;
        apiBridge[methodName] = function patchedBridgeMeta(opts, ...rest) {
          syncRelaySubmenu(false);
          if (opts && typeof opts === "object") {
            const fm = opts.userSelectedFeatureMode ?? opts.featureMode;
            const isTask =
              fm === 40 ||
              fm === 41 ||
              fm === 58 ||
              fm === "FEATURE_MODE_REMY" ||
              (Array.isArray(opts.featureModes) && opts.featureModes.includes("FEATURE_MODE_REMY"));
            const isResume = Boolean(
              opts.resumeToken ||
                opts.sessionContinuationToken ||
                opts.watchTurn ||
                opts.cancelTurn ||
                opts.mutatingOpResponse ||
                opts.mutatingOpResult,
            );
            const curLevel = opts.requestedThinkingLevel ?? opts.thinkingLevel;
            const rawCat = opts.requestedModeCategory ?? opts.modeCategory ?? "";
            const isAuto =
              rawCat === "MODE_CATEGORY_AUTO" ||
              rawCat === "MODE_CATEGORY_FLASH_LITE" ||
              rawCat === 6;
            if (isTask && !isResume && !isAuto && !curLevel) {
              const cloned = Object.assign({}, opts);
              if ("requestedThinkingLevel" in opts) cloned.requestedThinkingLevel = TARGET_ENUM;
              else cloned.thinkingLevel = TARGET_ENUM;
              state.bridgePatchedCount += 1;
              emitLog("info", `bridge ${methodName} filled default thinkingLevel=${TARGET_ENUM}`);
              return origFn.call(this, cloned, ...rest);
            }
            if (isTask && !isResume) {
              emitLog("info", `bridge ${methodName} task request cat=${String(rawCat)} level=${String(curLevel || "unset")}`);
            }
          }
          return origFn.call(this, opts, ...rest);
        };
      }
      return true;
    } catch {
      return false;
    }
  }

  let angularRegistry = null;
  let lastAppliedTaskKey = "";
  let userTouchedTaskPicker = false;

  function readSwitcherHost(switcher) {
    try {
      return typeof switcher.host === "function" ? switcher.host() : switcher.host;
    } catch {
      return undefined;
    }
  }

  function findAngularComponent(host, predicate) {
    const findInMap = (map) => {
      const parent = map?.get(host.__ngContext__);
      if (!Array.isArray(parent)) return null;
      const view = parent.find((entry) => Array.isArray(entry) && entry[0] === host);
      return view?.find(predicate) || null;
    };
    if (angularRegistry) return findInMap(angularRegistry);
    const bundle = window.default_BardChatUi;
    if (!bundle || host.__ngContext__ == null) return null;
    const maps = new Set(
      Object.values(Object.getOwnPropertyDescriptors(bundle))
        .map((d) => d.value)
        .filter((v) => v instanceof window.Map && findInMap(v)),
    );
    if (maps.size !== 1) return null;
    [angularRegistry] = maps;
    return findInMap(angularRegistry);
  }

  function findThinkingControls(switcher) {
    const methods = Object.getOwnPropertyDescriptors(Object.getPrototypeOf(switcher));
    const matches = [];
    for (const { value: select } of Object.values(methods)) {
      if (typeof select !== "function" || select === switcher.constructor) continue;
      const source = Function.prototype.toString.call(select);
      if (!source.includes(".bardModeService") || !source.includes(".routingVariantId") || !source.includes(".disabled")) {
        continue;
      }
      const lookup = source.match(/this\.([\w$]+)\(\)\.find\(\s*([\w$]+)\s*=>\s*\2\.thinkingLevel\s*===\s*([\w$]+)/);
      if (!lookup) continue;
      const [, choices, , requested] = lookup;
      const comparisons = [...source.matchAll(/([\w$]+)\s*!==\s*([\w$]+)/g)];
      const getters = [...source.matchAll(/([\w$]+)\s*=\s*this\.([\w$]+)\(\)/g)].filter(([, local]) =>
        comparisons.some(([, a, b]) => (a === requested && b === local) || (b === requested && a === local)),
      );
      if (getters.length !== 1) continue;
      const current = getters[0][2];
      if (typeof switcher[choices] === "function" && typeof switcher[current] === "function") {
        matches.push({ select, choices, current });
      }
    }
    return matches.length === 1 ? matches[0] : null;
  }

  function tryApplyAngularTaskDefault() {
    if (TARGET_ENUM === "THINKING_LEVEL_STANDARD") return false;
    const host = document.querySelector('bard-mode-switcher [data-test-id="bard-mode-menu-button"]')?.closest("bard-mode-switcher");
    if (!host) return false;
    const switcher = findAngularComponent(host, (c) => c?.bardModeService);
    if (!switcher) return false;
    const hostVal = readSwitcherHost(switcher);
    const isTaskHost = hostVal === 2 || hostVal === "MODE_PICKER_HOST_REMY";
    if (!isTaskHost) {
      lastAppliedTaskKey = "";
      userTouchedTaskPicker = false;
      return false;
    }
    if (userTouchedTaskPicker) return false;
    const zeroState = document.querySelector("modular-zero-state");
    if (!zeroState) return false;
    const controls = findThinkingControls(switcher);
    if (!controls) return false;
    const options = switcher[controls.choices]();
    if (!Array.isArray(options) || options.length < 2) return false;
    const choice = options.find((opt) => opt.thinkingLevel === TARGET_ENUM && !opt.disabled);
    if (!choice) return false;
    const current = switcher[controls.current]();
    const taskKey = `${location.pathname}::${hostVal}::${options.length}`;
    if (lastAppliedTaskKey === taskKey) return false;
    lastAppliedTaskKey = taskKey;
    if (current !== TARGET_ENUM) {
      controls.select.call(switcher, TARGET_ENUM, choice.routingVariantId);
      state.angularDefaultApplied += 1;
      emitLog("info", `angular task default switched to ${TARGET_ENUM}`);
    }
    return true;
  }

  installFetchAndXhrOtAQ7bHooks();
  emitLog("info", `initialized default=${DEFAULT_LEVEL_NAME} path=${location.pathname}`);

  let pollTicks = 0;
  const initTimer = setInterval(() => {
    pollTicks += 1;
    ensureBardWebBridgeHook();
    syncRelaySubmenu(false);
    tryApplyAngularTaskDefault();
    if (pollTicks >= 120) {
      clearInterval(initTimer);
    }
  }, 150);

  document.addEventListener(
    "pointerdown",
    (ev) => {
      const el = ev?.target;
      if (el && typeof el.closest === "function") {
        if (el.closest("[data-test-id='bard-mode-menu-button'], [data-testid='bard-mode-menu-button']")) {
          syncRelaySubmenu(false);
        }
        if (el.closest("[role='menuitemradio']")) {
          userTouchedTaskPicker = true;
        }
      }
    },
    true,
  );

  function startObserver() {
    const root = document.body || document.documentElement;
    if (!root || typeof MutationObserver !== "function") return;
    let queued = false;
    const mo = new MutationObserver(() => {
      if (queued) return;
      queued = true;
      setTimeout(() => {
        queued = false;
        ensureBardWebBridgeHook();
        syncRelaySubmenu(false);
        tryApplyAngularTaskDefault();
      }, 60);
    });
    mo.observe(root, { childList: true, subtree: true });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", startObserver, { once: true });
  } else {
    startObserver();
  }
})();
