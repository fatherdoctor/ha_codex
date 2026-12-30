**Waiting messages are kept when the app cannot read the saved queue at its start.** Before, the next message you
queued replaced the saved ones. Now the app leaves the saved queue as it is and refuses to queue more messages. It
tells you to check the storage of your device and to restart the app. When the queue can be read again after the
restart, the waiting messages go out in order. Until then the app also deletes no old chats by itself.
