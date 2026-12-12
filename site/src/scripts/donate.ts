// Copy-to-clipboard for the donation addresses. Progressive enhancement: the
// full address is always on the page as selectable text, so nothing breaks if
// this never runs, and every failure path still leaves the address selected
// so the visitor can copy it by hand.

const RESET_MS = 1600;

/** Select the address next to a button — the fallback when writing fails. */
function selectAddress(btn: HTMLElement): void {
  const code = btn.parentElement?.querySelector('.donate-address');
  if (!code || !window.getSelection || !document.createRange) return;

  const range = document.createRange();
  range.selectNodeContents(code);
  const selection = window.getSelection();
  if (!selection) return;
  selection.removeAllRanges();
  selection.addRange(range);
}

/** Pre-Clipboard-API path, still the only one that works in some in-app browsers. */
function legacyCopy(text: string): boolean {
  const field = document.createElement('textarea');
  field.value = text;
  field.setAttribute('readonly', '');
  field.style.position = 'fixed';
  field.style.opacity = '0';
  document.body.appendChild(field);
  field.select();

  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  document.body.removeChild(field);
  return ok;
}

document.querySelectorAll<HTMLButtonElement>('.donate-copy').forEach((btn) => {
  const original = (btn.textContent || '').trim();
  const copiedLabel = btn.getAttribute('data-copied-label') || original;
  let timer: number | undefined;

  function confirmCopied(): void {
    btn.textContent = copiedLabel;
    btn.classList.add('is-copied');
    if (timer !== undefined) window.clearTimeout(timer);
    timer = window.setTimeout(() => {
      btn.textContent = original;
      btn.classList.remove('is-copied');
    }, RESET_MS);
  }

  btn.textContent = original;

  btn.addEventListener('click', () => {
    const address = btn.getAttribute('data-copy');
    if (!address) return;

    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(address).then(confirmCopied, () => {
        if (legacyCopy(address)) confirmCopied();
        else selectAddress(btn);
      });
      return;
    }

    if (legacyCopy(address)) confirmCopied();
    else selectAddress(btn);
  });
});
