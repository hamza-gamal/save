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
    window.dispatchEvent(new CustomEvent("codev:firebase-auth", { detail: user || null }));
  }, () => resolveAuthReady(null));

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
