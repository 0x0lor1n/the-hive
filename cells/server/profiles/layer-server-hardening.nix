# A host on a public IP: SSH exposure, store housekeeping, deploy key.
# Bootloader and swap are platform facts (platform-*.nix).
{
  inputs,
  cell,
}: {host, ...}: {
  # Key-only over SSH; the password below is the console (VNC) recovery path,
  # which matters because impermanence wipes / on every boot.
  services.openssh.settings = {
    PermitRootLogin = "prohibit-password";
    PasswordAuthentication = false;
    KbdInteractiveAuthentication = false;
  };

  users.users.root.openssh.authorizedKeys.keyFiles = [
    (inputs.self.outPath + "/secrets/deploy.pub")
  ];

  # An internet-facing host must not inherit the fleet root password.
  assertions = [
    {
      assertion = host.rootHashedPassword != null;
      message = ''
        layer-server-hardening: host '${host.hostName}' has no rootHashedPassword.
        Set hosts.${host.hostName}.rootHashedPassword in secrets/globals.nix.age
        (mkpasswd --method=yescrypt).
      '';
    }
  ];

  nix.gc = {
    automatic = true;
    dates = "weekly";
    options = "--delete-older-than 7d";
  };
  nix.optimise.automatic = true;

  # A frozen kernel or PID1 comes back by itself instead of waiting for a
  # hand on the power button: the hardware watchdog resets the box when
  # systemd stops petting it. Oops and soft lockups become panics so they
  # reach the same path; hung_task stays a warning, a stalled disk I/O is
  # not a reason to drop the whole host. Where no /dev/watchdog exists
  # (virtio without the device) systemd logs once and goes on.
  systemd.watchdog = {
    runtimeTime = "30s";
    rebootTime = "10m";
  };
  boot.kernel.sysctl = {
    "kernel.panic" = 10;
    "kernel.panic_on_oops" = 1;
    "kernel.softlockup_panic" = 1;
  };
}
