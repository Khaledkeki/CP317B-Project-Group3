// Show a preview of each chosen photo, and a progress note while the comparison runs.
(() => {
  const form = document.getElementById('inspection-form');
  if (!form) return;
  for (const input of form.querySelectorAll('.file-input')) {
    input.addEventListener('change', () => {
      const preview = document.getElementById(`${input.id}-preview`);
      const file = input.files && input.files[0];
      if (!preview) return;
      const image = preview.querySelector('img');
      if (image.src) URL.revokeObjectURL(image.src);
      if (file && file.type.startsWith('image/')) {
        image.src = URL.createObjectURL(file);
        preview.hidden = false;
      } else {
        image.removeAttribute('src');
        preview.hidden = true;
      }
    });
  }
  form.addEventListener('submit', () => {
    const button = document.getElementById('inspection-submit');
    const busy = document.getElementById('inspection-busy');
    if (button) { button.disabled = true; button.setAttribute('aria-disabled', 'true'); }
    if (busy) busy.hidden = false;
  });
})();
