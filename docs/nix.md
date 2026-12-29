# NixOS and Home Manager

Add `github:pschmitt/bruvtab` as a flake input. Its packages are `bruvtab` (the
default), `chromeCrx` and `firefoxAddon` (alias `firefoxXpi`), the signed XPI.

For Chromium, either pin the packaged CRX or point the browser at the published
update manifest.

## Packaged extensions

```nix
{ config, pkgs, inputs, ... }:
let
  bruvtabPkg = inputs.bruvtab.packages.${pkgs.system}.bruvtab;
  bruvtabCrx = inputs.bruvtab.packages.${pkgs.system}.chromeCrx;
  bruvtabFirefoxAddon = inputs.bruvtab.packages.${pkgs.system}.firefoxAddon;
  extensionId = builtins.readFile "${bruvtabCrx}/extension-id";
in
{
  programs.firefox.profiles.default.extensions.packages = [
    bruvtabFirefoxAddon
  ];

  programs.chromium = {
    enable = true;
    extensions = [
      {
        id = extensionId;
        crxPath = "${bruvtabCrx}/bruvtab.crx";
        inherit (bruvtabPkg) version;
      }
    ];
    nativeMessagingHosts = [ bruvtabPkg ];
  };
}
```

## Automatic updates from GitHub releases

```nix
{
  programs.chromium.extensions = [
    {
      id = "edpgjheobdplebiikjgjgpmonakingef";
      updateUrl = "https://github.com/pschmitt/bruvtab/releases/latest/download/bruvtab-chrome-updates.xml";
    }
  ];
}
```
