// ==UserScript==
// @name         Unlock Copy & Right Click
// @namespace    ncodex.firefox
// @version      1.0
// @description  Возвращает выделение текста, копирование и контекстное меню на сайтах с искусственными запретами
// @match        *://*/*
// @exclude      https://docs.google.com/*
// @exclude      https://sheets.google.com/*
// @exclude      https://www.figma.com/*
// @grant        none
// @run-at       document-start
// ==/UserScript==

(function () {
  'use strict';
  for (const ev of ['copy', 'cut', 'selectstart', 'contextmenu']) {
    window.addEventListener(ev, (e) => e.stopPropagation(), true);
  }
  const style = document.createElement('style');
  style.textContent = '* { user-select: text !important; -moz-user-select: text !important; }';
  document.documentElement.appendChild(style);
})();
