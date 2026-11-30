// Ask before destructive owner actions (delete a menu item, remove hours, take a listing down).
for (const form of document.querySelectorAll('form[data-confirm]')) {
  form.addEventListener('submit', event => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
}
for (const button of document.querySelectorAll('button[data-confirm-button]')) {
  button.addEventListener('click', event => {
    if (!window.confirm(button.dataset.confirmButton)) event.preventDefault();
  });
}

// Show the new-location fields only when "New location…" is picked for a stop.
for (const select of document.querySelectorAll('select[data-new-location]')) {
  const fields = select.form.querySelector('[data-new-location-fields]');
  const required = fields ? [...fields.querySelectorAll('input[name$="city"], input[name$="latitude"], input[name$="longitude"]')] : [];
  function sync() {
    const isNew = select.value === 'new';
    if (fields) fields.hidden = !isNew;
    required.forEach(input => { input.required = isNew; });
  }
  select.addEventListener('change', sync);
  sync();
}

// Open the section a saved form came from (the URL hash), and hide broken menu thumbnails.
if (location.hash) {
  const target = document.querySelector(location.hash);
  if (target) target.scrollIntoView();
}
for (const image of document.querySelectorAll('img.thumb')) {
  image.addEventListener('error', () => image.remove(), { once: true });
}
