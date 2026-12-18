import { setUpPhoneAccount, startAccountSetup } from './devices';

/** Relink an existing phone user, then run the normal companion/network/account setup. */
export async function setUpExistingPhoneAccount(serial: string, userId: number) {
  const account = await setUpPhoneAccount(serial, userId);
  try {
    await startAccountSetup(account.profile.id);
  } catch (error) {
    const reason = error instanceof Error ? error.message : 'Setup could not start';
    throw new Error(`The account was added, but setup could not start. Open the account and retry setup. ${reason}`);
  }
  return account;
}
