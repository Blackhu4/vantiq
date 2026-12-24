# Server settings

`/setup` switches the modules on and picks their channels and roles. Everything finer is a setting:

```
/settings show topic: tickets
/settings change setting: ticket_hours_enabled value: on
/settings reset setting: ticket_hours_enabled
```

You need the **Manage Server** permission. The limits for the whole bot (custom commands, alerts, backups ...) are in `config.py`.

## welcome

| Setting | What it does | Values | Default |
|---|---|---|---|
| `welcome_format` | How the welcome message looks | embed, text, image | embed |
| `goodbye_format` | How the goodbye message looks | embed, text, image | embed |
| `goodbye_message` | Text of the goodbye message. Variables: {username} {server} {membercount} | up to 1000 characters, or none | {username} left the server. We now have {membercount} members. |
| `card_color` | Color of all pictures the bot draws for this server | #67e0ff | #8b7cff |
| `card_background` | Background of those pictures: an https link to an image | https://..., or none | none |

## levels

| Setting | What it does | Values | Default |
|---|---|---|---|
| `xp_min` | Least XP for a message | 1-500 | 15 |
| `xp_max` | Most XP for a message | 1-500 | 25 |
| `xp_cooldown` | Seconds between two messages that give XP | 5-3600 | 60 |
| `voice_xp` | XP for a minute in voice. 0 turns it off | 0-100 | 0 |
| `level_base` | XP for the first level | 10-100000 | 100 |
| `level_linear` | Extra XP for each further level | 0-10000 | 50 |
| `level_quadratic` | Extra XP that grows with the square of the level | 0-1000 | 5 |
| `level_format` | How the level-up message looks | embed, text, image | embed |

## economy

| Setting | What it does | Values | Default |
|---|---|---|---|
| `eco_rob` | Members may prank each other (/eco prank) | on, off | on |
| `eco_daily_min` | Least coins from /eco daily | 0-100000 | 200 |
| `eco_daily_max` | Most coins from /eco daily | 0-100000 | 350 |
| `eco_work_min` | Least coins from /eco work | 0-100000 | 40 |
| `eco_work_max` | Most coins from /eco work | 0-100000 | 150 |
| `games_reward` | Coins for winning a mini game | 0-100000 | 25 |

## verification

| Setting | What it does | Values | Default |
|---|---|---|---|
| `verify_new_role_id` | Role that members keep only until they are verified | @role, or none | none |
| `verify_log_id` | Channel for the verification log | #channel, or none | none |
| `verify_title` | Title of the panel | up to 200 characters, or none | none |
| `verify_text` | Text of the panel | up to 1500 characters, or none | none |
| `verify_button` | Text on the button | up to 80 characters, or none | none |
| `verify_color` | Color of the panel | #67e0ff | #57F287 |
| `verify_min_age_days` | Refuse accounts younger than this many days | 0-3650 | 0 |
| `verify_tries` | Wrong answers a member may give | 1-10 | 3 |
| `verify_fail` | What happens after too many wrong answers | wait, kick | wait |
| `verify_kick_minutes` | Kick members who aren't verified after this many minutes. 0 = never | 0-10080 | 0 |

## tickets

| Setting | What it does | Values | Default |
|---|---|---|---|
| `ticket_max_open` | Open tickets a member may have | 1-2 | 1 |
| `ticket_log_channel_id` | Channel for the transcripts | #channel, or none | none |
| `ticket_category_id` | Category for new tickets, if the panel has none | the ID of a category, or none | none |
| `ticket_welcome` | Extra text in a new ticket | up to 1500 characters, or none | none |
| `ticket_hours_enabled` | Use opening hours | on, off | off |
| `ticket_hours_mode` | Outside the opening hours: warn = open it with a note, block = refuse | warn, block | warn |
| `ticket_hours_start` | Opens at this hour | 0-23 | 9 |
| `ticket_hours_end` | Closes at this hour | 0-23 | 21 |
| `ticket_hours_weekend` | Open on weekends | on, off | on |
| `ticket_timezone` | Time zone of the opening hours, for example Europe/Budapest | Europe/Budapest | Europe/Budapest |
| `ticket_hours_message` | Text shown outside the opening hours | up to 500 characters, or none | none |
| `ticket_rating_enabled` | Ask for a rating after a ticket | on, off | on |
| `ticket_feedback_channel_id` | Channel for the ratings | #channel, or none | none |
| `ticket_dm_transcript` | Send the transcript to the member | on, off | off |
| `ticket_blocked_roles` | Roles that can't open tickets | @role @role, or none | none |

## automod

| Setting | What it does | Values | Default |
|---|---|---|---|
| `anti_spam` | Many messages in a short time | on, off | on |
| `automod_spam_count` | This many messages ... | 3-20 | 5 |
| `automod_spam_seconds` | ... within this many seconds are spam | 1-60 | 3 |
| `anti_repeated` | The same message again and again | on, off | on |
| `anti_mentions` | Too many mentions | on, off | on |
| `mention_limit` | Mentions allowed in a message | 2-50 | 5 |
| `anti_emojis` | Too many emojis | on, off | off |
| `emoji_limit` | Emojis allowed in a message | 2-100 | 8 |
| `anti_caps` | Too many capital letters | on, off | off |
| `caps_limit` | Capital letters allowed, in percent | 20-100 | 70 |
| `anti_invites` | Invites to other servers | on, off | on |
| `anti_links` | All links | on, off | off |
| `anti_scam` | Known scam links | on, off | on |
| `automod_masked_links` | Links whose text shows another address | on, off | on |
| `automod_shorteners` | Link shorteners | on, off | off |
| `automod_ads` | Advertising | on, off | off |
| `automod_zalgo` | Text with stacked accents | on, off | off |
| `automod_allowed_domains` | Websites that are always allowed | words separated by commas, or none | none |
| `automod_blocked_domains` | Websites that are never allowed | words separated by commas, or none | none |
| `automod_templates` | Ready-made word lists | profanity, hate, sexual, scam, ads; or none | none |
| `automod_languages` | Languages of those word lists | en, hu, de, es, fr, ja; or none | en |
| `automod_match` | Find words anywhere in the text, or only as whole words | part, word | part |
| `automod_notify` | Tell the member why a message was removed | on, off | on |
| `automod_edits` | Check edited messages too | on, off | on |
| `timeout_duration` | Length of a timeout in seconds | 60-2419200 | 300 |
| `whitelist_roles` | Roles that AutoMod ignores | @role @role, or none | none |
| `whitelist_channels` | Channels that AutoMod ignores | #channel #channel, or none | none |

## antiraid

| Setting | What it does | Values | Default |
|---|---|---|---|
| `antiraid_join_limit` | This many new members ... | 2-100 | 5 |
| `raid_window` | ... within this many seconds are a raid | 3-600 | 10 |
| `raid_action` | What happens to members who joined during the raid | alert, timeout, kick, ban | alert |
| `raid_verification` | Raise the server's verification level during a raid | on, off | off |
| `raid_pause_invites` | Pause invites during a raid | on, off | off |
| `raid_minutes` | Minutes until the lock ends | 1-1440 | 15 |
| `raid_channel_id` | Channel for raid alerts | #channel, or none | none |
| `raid_role_id` | Role that is pinged | @role, or none | none |
| `raid_min_age_days` | Accounts younger than this many days are suspicious. 0 = off | 0-3650 | 0 |
| `raid_no_avatar` | Accounts without a picture are suspicious | on, off | off |
| `raid_names` | Words in a name that are suspicious | words separated by commas, or none | none |
| `raid_unverified_bots` | Kick bots that Discord hasn't verified | on, off | off |
| `raid_join_action` | What happens to a suspicious account when it joins | alert, timeout, kick, ban | alert |

## gamenews

| Setting | What it does | Values | Default |
|---|---|---|---|
| `gamenews_stores` | Stores | epic, steam, gog; or none | epic, steam, gog |
| `gamenews_min_discount` | Smallest discount in percent | 10-100 | 75 |
| `gamenews_min_rating` | Lowest rating in percent | 0-100 | 70 |
| `gamenews_max` | Most games in one message | 1-25 | 8 |

## question

| Setting | What it does | Values | Default |
|---|---|---|---|
| `question_kinds` | Kinds of questions | own, opinion, trivia, song, artist, number; or none | own, opinion, trivia, song, artist, number |
| `question_reward` | Coins for a right answer | 0-100000 | 100 |
| `question_submit` | Members may send in questions | on, off | on |
| `question_thread` | Opinions are written in a thread | on, off | on |

## greetings

| Setting | What it does | Values | Default |
|---|---|---|---|
| `birthday_format` | How the birthday message looks | embed, text, image | text |
| `nameday_format` | How the name day message looks | embed, text, image | embed |
| `nameday_message` | Your own name day text | up to 500 characters, or none | none |
| `nameday_role_id` | Role that is pinged on name days | @role, or none | none |
| `nameday_quiet` | Only write when a member has a name day | on, off | off |

## invites

| Setting | What it does | Values | Default |
|---|---|---|---|
| `invites_format` | How the invite message looks | embed, text, image | embed |
| `invites_message` | Your own invite text | up to 500 characters, or none | none |
| `invites_leave` | Write when a member leaves, and who invited them | on, off | on |
| `invites_fake_days` | Accounts younger than this many days don't count | 0-365 | 7 |
