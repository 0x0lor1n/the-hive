{
  inputs,
  cell,
}: {config, ...}: {
  imports = [cell.profiles.secrets-agenix];

  # Same generator as the workstations: no trailing newline (zfs-key-sync).
  age.secrets.zfs-rpool-passphrase.generator.script = {pkgs, ...}: ''
    ${pkgs.coreutils}/bin/printf '%s' \
      "$(${pkgs.xkcdpass}/bin/xkcdpass --numwords=6 --delimiter=-)"
  '';

  zfsUnlock.passphraseFile = config.age.secrets.zfs-rpool-passphrase.path;
}
