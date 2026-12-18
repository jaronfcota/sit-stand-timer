This is a little app that I "created" with the use of AI tools. Throughout this process I am also learning very specifically how GitHub works so that I can have version control of this script and others that I should choose to "create" and have access to these scripts/apps from wherever.


things to do:
- ~~add a system tray icon thing~~
- ~~be able to adjust the size of the window~~
- ~~increase the resolution of the timer/make it look nicer~~
- ~~have a toggle to pause the timer whenever it changes from sit to stand and vice versa~~
- ~~have the timer "reset" to sit if on sit, have timer "reset" to stand if on stand~~
- perhaps also get this running on a web browser and then have a "pop-out" button that does this pop-out functionality
    - and can perhaps experimenting with hosting a server and such to keep this "app" running whenever i head to the url or whatever
- might need per-monitor dpi scaling to make the text look sharp
- ~~check and see if there is a taskbar icon associated with the applet or not, because it keeps disappearing on me on the work computer. Figure out a way to make it a selectable window, like by using alt tab and such. this might also be a pillow issue since pillow is not installed on the work computer.~~
    - also need to figure out a way that if the title bar is missing that is can still be selectable for alt tab because it keeps disappearing on me and I don't know where to go to find it other than go back to my original monitor setup or the task manager
- could also have a way to look at your stats
  - like how long the timer was running, at the times and dates these changes happened, when things were reset, etc.
    - perhaps a way to implement this could be that each second that ticks counts for that timer, and then also have a graph of what phase you were in throughout the day
  - can have graphs and a lot of stats about it
  - might have to save that data to a .json or something in your home directory with the ability to have "stat tracking" turned off\
  - essentially recreate the stats feature that's present in that one web sit-stand timer
  - can also have tabs that see sitting and standing stats for different time periods like the past day, past week, past month, past three months, past 6 months, etc.
  - and this data should be preserved as this applet is getting updated with other features
- perhaps have the applet ask whether you're fine with storing information in the APPDATA directory and have that be a toggle or something
  - as in make a toggle whether data can be stored and have that toggle default to off or something
- add a color selector for sitting and standing, and the stats colors should be the same as those ones
- change the taskbar icon, perhaps
- also have "lock" function the same way as "sleep" if that's possible

UX:
settings are saved in %APPDATA%\SitStandTimer\config.json
- might want to not do that or something, especially if putting this on work computer or another computer
