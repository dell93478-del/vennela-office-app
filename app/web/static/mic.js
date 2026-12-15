// Voice typing: a mic button under each greeting box (browser speech recognition).
(function () {
  var Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  var note = document.querySelector('#greeting .voice-note');
  if (!note) return;
  note.hidden = false;
  if (!Recognition) {
    note.textContent = 'This browser has no voice typing. Use Chrome, or the mic on your phone keyboard.';
    return;
  }
  var codes = { te: 'te-IN', hi: 'hi-IN', en: 'en-IN' };
  var errors = {
    'not-allowed': 'Microphone is blocked. Allow it for this site. On a phone the app must open over HTTPS.',
    'audio-capture': 'No microphone found.',
    'network': 'Voice typing needs internet.',
    'no-speech': 'Nothing heard. Tap the mic and try again.',
    'language-not-supported': 'This language is not available in this browser.'
  };
  var active = null; // { rec, button }

  document.querySelectorAll('#greeting textarea').forEach(function (field) {
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'mic';
    button.textContent = '🎤 Speak';
    button.setAttribute('aria-pressed', 'false');
    field.after(button);
    button.addEventListener('click', function () {
      var wasMine = active && active.button === button;
      if (active) active.rec.stop();
      if (!wasMine) start(field, button);
    });
  });

  function start(field, button) {
    var rec = new Recognition();
    rec.lang = codes[field.lang];
    rec.continuous = true;
    rec.onresult = function (e) {
      for (var i = e.resultIndex; i < e.results.length; i++) {
        if (!e.results[i].isFinal) continue;
        var said = e.results[i][0].transcript.trim();
        if (!said) continue;
        var old = field.value.replace(/\s+$/, '');
        field.value = old ? old + ' ' + said : said;
        field.dispatchEvent(new Event('input', { bubbles: true }));
      }
    };
    rec.onerror = function (e) { if (e.error !== 'aborted') note.textContent = errors[e.error] || 'Voice typing stopped: ' + e.error; };
    rec.onend = function () {
      button.textContent = '🎤 Speak';
      button.setAttribute('aria-pressed', 'false');
      if (active && active.rec === rec) active = null;
    };
    active = { rec: rec, button: button };
    note.textContent = 'Listening… check the text, then press Save.';
    button.textContent = '⏹ Stop';
    button.setAttribute('aria-pressed', 'true');
    rec.start();
  }

  // Stop listening before a form is sent.
  document.addEventListener('submit', function () { if (active) active.rec.abort(); });
})();
