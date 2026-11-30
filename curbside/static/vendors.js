for (const photo of document.querySelectorAll('.vendor-photo img')) {
  function usePlaceholder() {
    photo.remove();
  }

  photo.addEventListener('error', usePlaceholder, { once: true });
  if (photo.complete && photo.naturalWidth === 0) {
    usePlaceholder();
  }
}
