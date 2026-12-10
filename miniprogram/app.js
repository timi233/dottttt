App({
  // The host may inject a provisioned, user-approved vision provider.
  // Local photo analysis works without any provider, key, or account.
  visionProvider: null,
  getWardrobeVisionProvider() {
    return typeof this.visionProvider === 'function' ? this.visionProvider : null
  }
})
