/** What Phone Manager shows for the gallery fix on a checked phone. */
export interface GalleryFixMatch {
  serial: string;
  gallery_fixed: boolean | null;
  magisk_root: boolean;
  adb_root_possible?: boolean;
  flashing_available: boolean;
  usb: boolean;
}

export type GalleryFixState =
  | { kind: 'hidden' }
  | { kind: 'fixed' }
  | { kind: 'needed'; possible: boolean; how: string };

/** Hidden until the checked phone is the one selected and could be asked; then fixed, or needed with whether
 * Fix gallery can run: through su, or by rooting with a matching pair (unlocked, on USB, with a Magisk app). */
export function galleryFixState(match: GalleryFixMatch | null, serial: string, canRoot: boolean): GalleryFixState {
  if (!match || match.serial !== serial || match.gallery_fixed == null) return { kind: 'hidden' };
  if (match.gallery_fixed) return { kind: 'fixed' };
  if (match.magisk_root) return { kind: 'needed', possible: true, how: 'Change the setting through su' };
  if (match.adb_root_possible) {
    return { kind: 'needed', possible: true, how: 'Change the setting through ADB root, then turn ADB back to the shell user' };
  }
  if (match.flashing_available && match.usb && canRoot) {
    return { kind: 'needed', possible: true, how: 'Root with the matching pair, change the setting, then flash the original back' };
  }
  return { kind: 'needed', possible: false, how: 'Needs su or Rooted debugging on the phone, or a matching image pair with an unlocked bootloader on USB' };
}
