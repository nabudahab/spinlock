# Spinlock

A standalone cycling world for Bluetooth smart trainers: ride Indiana courses or a random circuit
in either a pixel-art window or a 3D terminal view, with ERG workouts, heart rate and
VirtualRide GPX export. The download is one native executable with everything inside. You don't need
Python or Rust.

## Which file

| Computer | Download |
|---|---|
| Windows 10 or 11 | `spinlock-windows-x86_64.zip` |
| Mac with Apple silicon (M1 and later) | `spinlock-macos-arm64.tar.gz` |
| Mac with an Intel processor | `spinlock-macos-x86_64.tar.gz` |
| Linux PC | `spinlock-linux-x86_64.tar.gz` |
| Raspberry Pi or other 64-bit ARM Linux | `spinlock-linux-arm64.tar.gz` |

## Start

**Windows.** Unzip the file, then double-click `spinlock.exe`. Windows may say "Windows protected your PC" because the program isn't signed:
click **More info**, then **Run anyway**.

**macOS.** Double-click the download to unpack it, open Terminal, and run:

    cd ~/Downloads
    xattr -d com.apple.quarantine spinlock    # the program isn't signed by Apple
    ./spinlock

Allow Bluetooth access for Terminal when macOS asks (System Settings, Privacy & Security, Bluetooth).

**Linux.** Unpack it and run it. Bluetooth needs BlueZ, which most desktops have:

    tar xzf spinlock-linux-*.tar.gz
    ./spinlock

Spinlock opens on a menu of courses. Pick one, select **Connect sensors** to pair your trainer and
heart-rate strap, choose a workout, then **Start ride**. Spinlock remembers the sensors and connects them by
itself the next time. **Demo ride** needs no trainer. For the terminal version, run `spinlock --terminal`.

Select **New workout** in setup to name a workout and add steps in seconds at a percentage of FTP
or choose **Free**. **Save & select** makes it ready to ride. Choose **Workout** to cycle through saved plans.

## Ride

Every lap leads straight into the next. When your intervals end you can keep riding freely in the
same recording. In a ride, **Space** pauses and resumes, **Q** saves for later, **F11** fills the screen, and **F** finishes and saves your ride as a GPX file in an
`exports` folder inside the folder you started it from. In the terminal version, a bigger terminal
shows more, such as pacer names and, from 96 columns wide, a route map.

You can also start directly:

    spinlock --gui --demo --route late-for-class           # open the graphical ride window
    spinlock --gui --demo --gui-stats                      # ride and print FPS every five seconds
    spinlock --demo --route kerber --workout intervals     # try it without a trainer
    spinlock --scan                                        # list nearby Bluetooth devices
    spinlock --trainer "Trainer name" --hr "Strap name" --route nicotine
    spinlock --trainer "Trainer name" --workout intervals --ftp 230

Wake the trainer and heart-rate strap first, and close any other app connected to the trainer.
`spinlock --help` lists every option. More at https://github.com/nabudahab/spinlock.
