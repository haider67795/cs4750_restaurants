const gallery = document.querySelector('[data-gallery]');
if (gallery) {
  const photos = [...gallery.querySelectorAll('img')];
  const controls = gallery.querySelector('.gallery-dots');
  const buttons = controls ? [...controls.querySelectorAll('button')] : [];

  function showPhoto(index) {
    photos.forEach((photo, i) => { photo.hidden = i !== index; });
    buttons.forEach((button, i) => { button.setAttribute('aria-pressed', String(i === index)); });
  }

  if (controls) controls.hidden = false;
  buttons.forEach((button, index) => button.addEventListener('click', () => showPhoto(index)));
  photos.forEach((photo, index) => {
    function hideBrokenPhoto() {
      const wasVisible = !photo.hidden;
      photo.hidden = true;
      if (buttons[index]) buttons[index].hidden = true;
      const next = buttons.findIndex(button => !button.hidden);
      if (wasVisible && next !== -1) showPhoto(next);
      if (controls && buttons.filter(button => !button.hidden).length < 2) controls.hidden = true;
    }
    photo.addEventListener('error', hideBrokenPhoto, { once: true });
    if (photo.complete && photo.naturalWidth === 0) hideBrokenPhoto();
  });
}

for (const photo of document.querySelectorAll('.menu-thumbnail')) {
  const hideBrokenPhoto = () => photo.remove();
  photo.addEventListener('error', hideBrokenPhoto, { once: true });
  if (photo.complete && photo.naturalWidth === 0) hideBrokenPhoto();
}

for (const form of document.querySelectorAll('[data-delete-review]')) {
  form.addEventListener('submit', event => {
    if (!window.confirm('Delete your review?')) event.preventDefault();
  });
}
