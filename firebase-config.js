/* Firebase web configuration for CodevSave (shared CODEV auth, isolated Firestore collection). */
(function () {
  const firebaseConfig = {
    apiKey: "AIzaSyBlXhmRckcbwsAc9uX432CEnEbDRc3k7HE",
    authDomain: "table-hub-514616.firebaseapp.com",
    projectId: "table-hub-514616",
    storageBucket: "table-hub-514616.firebasestorage.app",
    messagingSenderId: "592566520210",
    appId: "1:592566520210:web:57bf5c0c38aa05c9b5194b"
  };

  if (typeof firebase === "undefined") {
    console.warn("Firebase SDK unavailable (running offline/local without CDN).");
    return;
  }

  const app = firebase.apps.length ? firebase.app() : firebase.initializeApp(firebaseConfig);
  const auth = app.auth();
  const db = app.firestore();
  try {
    db.settings({ experimentalAutoDetectLongPolling: true, merge: true });
  } catch {}

  let resolveAuthReady;
  let phoneConfirmation = null;
  let phoneRecaptchaVerifier = null;

  const clearPhoneVerification = () => {
    phoneConfirmation = null;
    if (phoneRecaptchaVerifier) {
      phoneRecaptchaVerifier.clear();
      phoneRecaptchaVerifier = null;
    }
  };

  const authReady = new Promise(resolve => {
    resolveAuthReady = resolve;
  });

  const persistenceReady = auth.setPersistence(firebase.auth.Auth.Persistence.LOCAL).catch(() =>
    auth.setPersistence(firebase.auth.Auth.Persistence.SESSION)
  );

  auth.onAuthStateChanged(user => {
    resolveAuthReady(user || null);
    if (user && user.uid) {
      try {
        localStorage.setItem("codev_sso_profile", JSON.stringify({
          uid: user.uid, email: user.email || "", displayName: user.displayName || "", photoURL: user.photoURL || "", updatedAt: Date.now()
        }));
      } catch {}
    }
    window.dispatchEvent(new CustomEvent("codev:firebase-auth", { detail: user || null }));
    renderSaveSsoPrompt(user || null);
  }, () => resolveAuthReady(null));

  function renderSaveSsoPrompt(user) {
    const existing = document.getElementById("codevMetaSsoBar");
    if (user) { existing?.remove(); return; }
    if (existing) return;
    let sso = null;
    try { sso = JSON.parse(localStorage.getItem("codev_sso_profile") || "null"); } catch {}
    if (!sso || !sso.uid || localStorage.getItem("codev_sso_dismissed_save") === sso.uid) return;
    const isAr = document.documentElement.lang === "ar";
    const name = sso.displayName || (sso.email ? sso.email.split("@")[0] : "CODEV User");
    const esc = s => String(s || "").replace(/[&<>"']/g, m => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[m]));
    const bar = document.createElement("div");
    bar.id = "codevMetaSsoBar";
    bar.style.cssText = "position:fixed;bottom:16px;right:16px;z-index:9500;max-width:340px;background:#13141b;color:#f4f4f5;border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:12px 14px;box-shadow:0 16px 40px rgba(0,0,0,0.55);display:flex;align-items:center;gap:10px;font-family:inherit;font-size:13px;";
    bar.innerHTML = `<div style="width:36px;height:36px;border-radius:50%;background:#e11d48;color:#fff;display:grid;place-items:center;font-weight:700;flex-shrink:0;overflow:hidden;">${sso.photoURL ? `<img src="${esc(sso.photoURL)}" alt="" style="width:100%;height:100%;object-fit:cover;">` : esc(name.charAt(0).toUpperCase())}</div><div style="min-width:0;flex:1;"><div style="font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(isAr ? "المتابعة باسم " + name : "Continue as " + name)}</div><div style="font-size:11.5px;color:#9ca3af;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(sso.email || "")}</div></div><button type="button" data-sso-go style="border:0;background:#e11d48;color:#fff;font-weight:700;font-size:12px;padding:7px 11px;border-radius:9px;cursor:pointer;flex-shrink:0;">${isAr ? "متابعة" : "Continue"}</button><button type="button" data-sso-no aria-label="Dismiss" style="border:0;background:transparent;color:#9ca3af;font-size:15px;padding:4px 6px;cursor:pointer;flex-shrink:0;">×</button>`;
    bar.querySelector("[data-sso-go]")?.addEventListener("click", () => {
      bar.remove();
      const provider = new firebase.auth.GoogleAuthProvider();
      provider.setCustomParameters({ prompt: "select_account", ...(sso.email ? { login_hint: sso.email } : {}) });
      auth.signInWithPopup(provider).catch(() => {});
    });
    bar.querySelector("[data-sso-no]")?.addEventListener("click", () => {
      try { localStorage.setItem("codev_sso_dismissed_save", sso.uid); } catch {}
      bar.remove();
    });
    document.body?.appendChild(bar);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { if (!auth.currentUser) renderSaveSsoPrompt(null); });
  } else if (!auth.currentUser) {
    renderSaveSsoPrompt(null);
  }

  let deferredInstall = null;
  window.addEventListener("beforeinstallprompt", e => {
    e.preventDefault();
    deferredInstall = e;
    if (window.matchMedia?.("(display-mode: standalone)")?.matches || document.getElementById("codevPwaPill")) return;
    const isAr = document.documentElement.lang === "ar";
    const pill = document.createElement("button");
    pill.id = "codevPwaPill";
    pill.type = "button";
    pill.style.cssText = "position:fixed;bottom:16px;left:16px;z-index:9400;display:inline-flex;align-items:center;gap:8px;border:1px solid rgba(225,29,72,0.45);background:#13141b;color:#f4f4f5;border-radius:999px;padding:9px 15px;font:600 12.5px inherit;cursor:pointer;box-shadow:0 12px 28px rgba(0,0,0,0.48);";
    pill.innerHTML = `<i class="fa-solid fa-download" style="color:#fb7185;"></i><span>${isAr ? "تثبيت التطبيق" : "Install App"}</span>`;
    pill.addEventListener("click", async () => {
      if (!deferredInstall) return;
      deferredInstall.prompt();
      try { await deferredInstall.userChoice; } catch {}
      deferredInstall = null;
      pill.remove();
    });
    document.body?.appendChild(pill);
  });

  const userRef = uid => db.collection("users").doc(uid);

  window.CodevFirebase = {
    auth,
    db,
    authReady,
    persistenceReady,

    async signInWithGooglePopup() {
      const provider = new firebase.auth.GoogleAuthProvider();
      provider.setCustomParameters({ prompt: "select_account" });
      const result = await auth.signInWithPopup(provider);
      return result.user;
    },

    async signInWithEmail(email, password) {
      const result = await auth.signInWithEmailAndPassword(email, password);
      return result.user;
    },

    async createEmailAccount(email, password, displayName) {
      const result = await auth.createUserWithEmailAndPassword(email, password);
      if (displayName) await result.user.updateProfile({ displayName });
      return result.user;
    },

    async requestPhoneVerification(phoneNumber, linkToCurrentUser = false) {
      clearPhoneVerification();
      const container = document.getElementById("phoneRecaptchaContainer");
      if (!container) throw new Error("Phone verification container is missing.");
      phoneRecaptchaVerifier = new firebase.auth.RecaptchaVerifier(container, { size: "invisible" });
      try {
        phoneConfirmation = linkToCurrentUser && auth.currentUser
          ? await auth.currentUser.linkWithPhoneNumber(phoneNumber, phoneRecaptchaVerifier)
          : await auth.signInWithPhoneNumber(phoneNumber, phoneRecaptchaVerifier);
      } catch (err) {
        clearPhoneVerification();
        throw err;
      }
    },

    async verifyPhoneCode(code) {
      if (!phoneConfirmation) throw new Error("Request a phone verification code first.");
      const result = await phoneConfirmation.confirm(code);
      clearPhoneVerification();
      return result.user;
    },

    cancelPhoneVerification: clearPhoneVerification,

    async signOut() {
      await auth.signOut();
    },

    async loadAccount(uid) {
      const root = userRef(uid);
      const [itemsSnap, settingsSnap] = await Promise.all([
        root.collection("saves").get({ source: "server" }),
        root.collection("settings").doc("codevsave").get({ source: "server" })
      ]);
      return {
        records: itemsSnap.docs.map(doc => doc.data()),
        settings: settingsSnap.exists ? settingsSnap.data() : {}
      };
    },

    async saveRecords(uid, records) {
      if (!Array.isArray(records) || !records.length) return;
      const savesRef = userRef(uid).collection("saves");
      for (let offset = 0; offset < records.length; offset += 25) {
        const chunk = records.slice(offset, offset + 25);
        const batch = db.batch();
        chunk.forEach(record => {
          const docId = encodeURIComponent(String(record.id));
          batch.set(savesRef.doc(docId), record);
        });
        await batch.commit();
      }
    },

    async deleteRecord(uid, id) {
      if (!uid || !id) return;
      await userRef(uid).collection("saves").doc(encodeURIComponent(String(id))).delete();
    },

    async saveSettings(uid, settings) {
      if (!settings) return;
      await userRef(uid).collection("settings").doc("codevsave").set({
        ...settings,
        serverTime: firebase.firestore.FieldValue.serverTimestamp()
      }, { merge: true });
    },

    watchAccount(uid, handlers, onError) {
      const root = userRef(uid);
      const unsubSaves = root.collection("saves").onSnapshot(
        snap => {
          handlers?.onRecords?.(snap.docs.map(d => d.data()), {
            fromCache: snap.metadata.fromCache,
            hasPendingWrites: snap.metadata.hasPendingWrites
          });
        },
        err => onError?.(err)
      );
      const unsubSettings = root.collection("settings").doc("codevsave").onSnapshot(
        snap => {
          handlers?.onSettings?.(snap.exists ? snap.data() : {}, {
            fromCache: snap.metadata.fromCache,
            hasPendingWrites: snap.metadata.hasPendingWrites
          });
        },
        err => onError?.(err)
      );
      return () => {
        unsubSaves();
        unsubSettings();
      };
    }
  };
})();
