import { CleanProgress, fetchPhoneClean, startPhoneClean } from './devices';

/** Cleaning owns deletion of the PC account. Never fall back to deleting it separately. */
export async function cleanPhoneAccount(
  profileId: string,
  onProgress: (progress: CleanProgress) => void = () => {},
): Promise<CleanProgress> {
  let progress = await startPhoneClean(profileId);
  onProgress(progress);
  while (progress.state === 'running') {
    await new Promise(resolve => setTimeout(resolve, 1000));
    try {
      progress = await fetchPhoneClean(profileId);
    } catch (error) {
      const reason = error instanceof Error ? error.message : 'Connection lost';
      throw new Error(`Cleaning may still be running. Refresh the phone before retrying. ${reason}`);
    }
    onProgress(progress);
  }
  return progress;
}
