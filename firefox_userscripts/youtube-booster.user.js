// ==UserScript==
// @name         YouTube Booster (Auto HD + No Idle Pause)
// @namespace    ncodex.firefox
// @version      1.0
// @description  Автоматически выбирает высокое качество (1080p+) и убирает паузу "Вы ещё смотрите?"
// @match        https://www.youtube.com/*
// @grant        none
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';
  const PREFERRED = ['hd1080', 'hd1440', 'hd2160', 'hd720'];

  function setBestQuality() {
    const player = document.getElementById('movie_player');
    if (!player || typeof player.getAvailableQualityLevels !== 'function') return;
    const levels = player.getAvailableQualityLevels();
    if (!levels || !levels.length) return;
    const target = PREFERRED.find((q) => levels.includes(q)) || levels[0];
    if (target && player.getPlaybackQuality && player.getPlaybackQuality() !== target) {
      if (typeof player.setPlaybackQualityRange === 'function') {
        player.setPlaybackQualityRange(target, target);
      } else if (typeof player.setPlaybackQuality === 'function') {
        player.setPlaybackQuality(target);
      }
    }
  }

  function dismissStillWatching() {
    const dlg = document.querySelector('yt-confirm-dialog-renderer');
    if (dlg && dlg.offsetParent !== null) {
      const btn = dlg.querySelector('#confirm-button button, tp-yt-paper-button#confirm-button');
      if (btn) btn.click();
    }
  }

  window.addEventListener('yt-navigate-finish', () => setTimeout(setBestQuality, 1200));
  setTimeout(setBestQuality, 1500);
  setInterval(dismissStillWatching, 15000);
})();
